"""Read only inert Git conversion settings while isolating executable configuration."""
import os
import subprocess

# Object paths add another 52 characters under an otherwise valid workspace.
# Keep the option process-local, including when GIT_* overrides are stripped.
GIT_PATH_FLAGS = ("-c", "core.longpaths=true") if os.name == "nt" else ()


def safe_git_settings(path, env):
    probe_env = env.copy()
    probe_env.pop('GIT_CONFIG_NOSYSTEM', None)
    probe_env.pop('GIT_CONFIG_GLOBAL', None)
    allowed = {
        'core.autocrlf': {'true': 'true', 'yes': 'true', 'on': 'true', '1': 'true',
                          'false': 'false', 'no': 'false', 'off': 'false', '0': 'false', 'input': 'input'},
        'core.filemode': {'true': 'true', 'yes': 'true', 'on': 'true', '1': 'true',
                          'false': 'false', 'no': 'false', 'off': 'false', '0': 'false'},
        'core.eol': {'lf': 'lf', 'crlf': 'crlf', 'native': 'native'},
    }
    try:
        result = subprocess.run(['git', *GIT_PATH_FLAGS, '-C', str(path), 'config', '--includes', '--null', '--list'],
                                env=probe_env, capture_output=True, timeout=20,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (OSError, subprocess.TimeoutExpired):
        return []
    if result.returncode:
        return []
    values = {}
    for entry in result.stdout.split(b'\0'):
        key, sep, value = entry.partition(b'\n')
        try:
            name = key.decode('ascii').lower()
            normalized = value.decode('ascii').strip().lower()
        except UnicodeDecodeError:
            continue
        if sep and name in allowed:
            # Invalid higher-precedence values must not expose a lower-precedence value.
            values[name] = allowed[name].get(normalized)
    return [arg for key, value in values.items() if value is not None for arg in ('-c', f'{key}={value}')]


def trusted_credential_helper():
    """Allow only Git for Windows' installed GCM selected by system/user config."""
    import shutil
    from pathlib import Path

    if os.name != 'nt':
        return None
    git = shutil.which('git')
    if not git:
        return None
    git_path = Path(git).resolve()
    roots = [Path(value) / 'Git' for name in ('ProgramFiles', 'ProgramFiles(x86)')
             if (value := os.environ.get(name))]
    if os.environ.get('LOCALAPPDATA'):
        roots.append(Path(os.environ['LOCALAPPDATA']) / 'Programs' / 'Git')
    root = next((root.resolve() for root in roots
                 if git_path == (root / 'mingw64' / 'bin' / 'git.exe').resolve()
                 or git_path == (root / 'cmd' / 'git.exe').resolve()
                 or git_path == (root / 'bin' / 'git.exe').resolve()), None)
    if root is None:
        return None
    helper = (root / 'mingw64' / 'bin' / 'git-credential-manager.exe').resolve()
    if not helper.is_file() or helper.parent != (root / 'mingw64' / 'bin').resolve():
        return None
    # Git interprets helper values through a shell; reject shell metacharacters in paths.
    helper_name = helper.as_posix()
    if any(char in helper_name for char in '"\'`$\\\r\n!&|;<>'):
        return None
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(('GIT_', 'GCM_'))}
    selected = []
    try:
        for scope in ('--system', '--global'):
            result = subprocess.run([str(git_path), 'config', scope, '--includes', '--null',
                                     '--get-all', 'credential.helper'], env=env,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20,
                                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            if result.returncode not in (0, 1):
                return None
            for value in result.stdout.split(b'\0')[:-1]:
                name = value.decode('utf-8', errors='strict').strip()
                if not name:
                    selected.clear()
                else:
                    selected.append(name)
    except (OSError, UnicodeError, subprocess.SubprocessError):
        return None
    return helper_name if selected and all(value == 'manager' for value in selected) else None
