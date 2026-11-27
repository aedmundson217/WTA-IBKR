@echo off
REM ICT-Silver-Bullet-Nano.bat — USER 2026-11-23 (paper)
call C:\Projects\b-team\ibkr_mcp_server\venv\Scripts\activate.bat
cd /d C:\Projects\AI-Trading\WTA-IBKR
python C:\Projects\AI-Trading\WTA-IBKR\ICT-Silver-Bullet-Nano.py --paper %*
