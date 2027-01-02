@echo off
chcp 65001 >nul
setlocal EnableExtensions DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
if not "%~2"=="" goto usage
if not "%~1"=="" if /i not "%~1"=="--check" goto usage

echo AoiTalk のセットアップ環境を確認します。
set "PYTHON_CMD="
if exist "venv\Scripts\python.exe" set "PYTHON_CMD=%CD%\venv\Scripts\python.exe"
if not defined PYTHON_CMD for /f "usebackq delims=" %%P in (`py -3.12 -B scripts\python_312_gate.py --print-executable 2^>nul`) do set "PYTHON_CMD=%%P"
if not defined PYTHON_CMD for /f "usebackq delims=" %%P in (`python -B scripts\python_312_gate.py --print-executable 2^>nul`) do set "PYTHON_CMD=%%P"
if not defined PYTHON_CMD goto python_error
"%PYTHON_CMD%" -B scripts\python_312_gate.py
if errorlevel 1 goto python_error

"%PYTHON_CMD%" -B scripts\setup_native.py preflight
if errorlevel 1 exit /b 1
if /i "%~1"=="--check" exit /b 0

echo .env と PostgreSQL を準備します。
set "DB_MODE="
for %%F in (true 1 yes on) do if /i "%AOITALK_SKIP_DB_SETUP%"=="%%F" set "DB_MODE=-ConfigureOnly"
powershell.exe -NoProfile -File scripts\setup_env_db.ps1 %DB_MODE%
if errorlevel 1 (
    echo [エラー] .env または PostgreSQL の準備に失敗しました。ローカル導入時は管理者権限も確認してください。
    exit /b 1
)

echo Python 仮想環境と依存を準備します。
if not exist "venv\Scripts\python.exe" "%PYTHON_CMD%" -m venv venv
if errorlevel 1 goto python_error
if not exist "venv\Scripts\python.exe" goto python_error
call venv\Scripts\activate.bat
if errorlevel 1 goto python_error
python -m pip install --upgrade pip
if errorlevel 1 exit /b 1
echo Windows/NVIDIA環境を検出し、PyTorch CUDA経路を準備中...
python scripts\windows_torch_setup.py install
if errorlevel 1 (
    echo [エラー] NVIDIA環境の検出またはPyTorch CUDA版の導入に失敗しました。
    exit /b 1
)
python -m pip install -e ".[audio,windows,test,irodori,yomi-linter]"
if errorlevel 1 (
    echo [エラー] Python依存パッケージのインストールに失敗しました。
    exit /b 1
)
rem DACVAE's descript-audiotools dependency pins protobuf<3.20, while AoiTalk
rem (mem0ai) requires protobuf>=5.29.6.  Keep the existing protobuf and install
rem the codec plus its runtime imports explicitly, rather than allowing pip to
rem downgrade the memory stack through the DACVAE transitive dependency.
python -m pip install --no-deps "dacvae @ git+https://github.com/facebookresearch/dacvae@414c20785fc3a28373073ea8ef7a1316eeeaca6e"
if errorlevel 1 (
    echo [エラー] DACVAE本体のインストールに失敗しました。
    exit /b 1
)
python -m pip install --no-deps descript-audiotools==0.7.2
if errorlevel 1 (
    echo [エラー] DACVAE音声ランタイムのインストールに失敗しました。
    exit /b 1
)
python -m pip install absl-py argbind einops ffmpy ipython julius librosa markdown2 matplotlib ^
    flatten-dict importlib-resources pyloudnorm pystoi randomname rich scipy soundfile ^
    tensorboard torch-stoi
if errorlevel 1 (
    echo [エラー] Irodori-TTS依存パッケージのインストールに失敗しました。
    exit /b 1
)
rem Keep the existing datasets/memory dependency range coherent after the
rem explicit CUDA wheel install, and make the two small runtime dependencies
rem required by argbind/randomname explicit for reproducible setup.
python -m pip install "fsspec[http]>=2023.1.0,<=2026.4.0" "setuptools>=80.9.0" docstring-parser fire
if errorlevel 1 (
    echo [エラー] Python補助依存パッケージの整合性調整に失敗しました。
    exit /b 1
)
echo EmbeddingGemma 2専用worker環境を準備中...
python scripts\setup_embeddinggemma2_worker.py --host-check
if errorlevel 1 (
    echo [エラー] EmbeddingGemma 2 workerまたはhostの依存検証に失敗しました。
    exit /b 1
)
echo インストール後のPyTorch/CUDAランタイムを検証中...
python scripts\windows_torch_setup.py verify
if errorlevel 1 (
    echo [エラー] 最終PyTorchランタイム検証に失敗しました。NVIDIA環境でCPU-only版へ置換されていないか確認してください。
    exit /b 1
)

echo.
echo ネイティブ実行環境を準備します。
"%CD%\venv\Scripts\python.exe" -B scripts\setup_native.py prepare
if errorlevel 1 exit /b 1
echo セットアップを完了しました。run.bat で起動できます。
exit /b 0

:python_error
echo [エラー] Python 3.12 以上が必要です。既存の venv は削除せず、環境を確認してください。
exit /b 1

:usage
echo 使い方: setup.bat [--check]
exit /b 2
