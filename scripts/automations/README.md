# Registered automation scripts

Install reviewed .py or .ps1 scripts in this directory and add a stable ID to manifest.json: {"my_script":{"file":"my_script.py","timeout_seconds":60}}.
The procedure registered_script accepts script_id and an optional input object. stdin is UTF-8 JSON including run_id, input, and previous step output. stdout must be one JSON value. Errors/timeouts are recorded without automatically repeating a possibly completed side effect. Admin-only execution; this is trusted host code, not an OS sandbox. Do not load or execute arbitrary code from the input.
