@echo off
REM Update ngrok URL in openapi.yaml (auto-detect from ngrok API)
echo ========================================
echo Update ngrok URL in openapi.yaml
echo ========================================
echo.

cd /d "%~dp0"

REM Use Python script for better JSON parsing
python update_ngrok_url_auto.py

if errorlevel 1 (
    echo.
    echo Fallback: Manual input
    echo.
    set /p ngrok_url="Enter ngrok HTTPS URL manually: "
    if not "%ngrok_url%"=="" (
        python -c "import pathlib, re; p = pathlib.Path('openapi.yaml'); c = p.read_text(encoding='utf-8'); c = re.sub(r'(servers:\s*\n\s*-\s*url:\s*)(.+)', r'\1%ngrok_url%', c); p.write_text(c, encoding='utf-8'); print('Updated')"
    )
)

pause

