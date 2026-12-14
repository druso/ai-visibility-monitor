#!/bin/sh
# Container entry point for the dashboard: Streamlit only. Collection, the job queue and the rebuild after a parser
# or rule change (collection/derived.py) run from a separate cron service (`python src/tick.py`, see src/tick.py);
# docker-compose.yml runs it every 15 minutes next to this one. Nothing is rebuilt here: on Railway the dashboard is
# Serverless and wakes often, and a rebuild would race a running tick.
echo "start.sh: starting the dashboard"
exec streamlit run src/app.py --server.address=0.0.0.0 --server.port=8501 \
    --server.headless=true --browser.gatherUsageStats=false
