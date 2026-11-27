@echo off
REM ORB-Botv3-Nano-IBKR.bat — USER 2026-11-23 (paper)
call C:\Projects\b-team\ibkr_mcp_server\venv\Scripts\activate.bat
cd /d C:\Projects\AI-Trading\WTA-IBKR
python C:\Projects\AI-Trading\WTA-IBKR\ORB-Botv3-Nano-IBKR.py --paper %*
