@echo off
cd /d C:\Users\SarveshSingh\Downloads\personal\projects\AI agent malacious tracker
pip install -e .
echo.
echo ==========================================
echo LOOP CLI installed successfully!
echo.
echo You can now run from ANY directory:
echo   loop                   # Start interactive TUI
echo   loop --gui             # Start web interface
echo   loop --theme dark      # Dark theme TUI
echo   loop --compact         # Compact layout
echo   loop tui --theme light # Light theme TUI
echo.
echo After installation, close and reopen PowerShell,
echo or run: setx PATH "%PATH%;%APPDATA%\Python\Python315\Scripts"
echo.
