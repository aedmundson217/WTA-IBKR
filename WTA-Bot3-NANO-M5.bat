@echo off
REM WTA-Bot3-NANO-M5.bat — USER 2026-11-23 (paper)
call C:\Projects\b-team\ibkr_mcp_server\venv\Scripts\activate.bat
cd /d C:\Projects\AI-Trading\WTA-IBKR
python C:\Projects\AI-Trading\WTA-IBKR\WTA-Bot3.py --config WTA-Bot3-NANO-M5.cfg --paper %*
