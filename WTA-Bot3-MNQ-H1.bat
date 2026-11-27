@echo off
REM WTA-Bot3 MNQ-H1 (WTA-Bot2 on 1-hour signals, MNQ only) via IB Gateway — PAPER. Extra args pass through, e.g. --dry-run
REM Its OWN account + Gateway: set [IBKR] PaperAccountId / PaperPort in WTA-Bot3-MNQ-H1.cfg first (it refuses to start otherwise).
REM Shares nothing with WTA-Bot / WTA-Bot2 or the other WTA-Bot3 variant — can run alongside them.
call C:\Projects\b-team\ibkr_mcp_server\venv\Scripts\activate.bat
cd /d C:\Projects\AI-Trading\WTA-IBKR
python C:\Projects\AI-Trading\WTA-IBKR\WTA-Bot3.py --config C:\Projects\AI-Trading\WTA-IBKR\WTA-Bot3-MNQ-H1.cfg --paper %*
