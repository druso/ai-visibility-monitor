#!/bin/sh
# Container entry point for the settings app: Streamlit only. Collection and the job queue run from a separate cron
# service (`python src/tick.py`, see src/tick.py); docker-compose.yml runs it every 15 minutes next to this one.
# Nothing is brought up to date here: on Railway the settings app is Serverless and wakes often, and that would race a
# running tick.
echo "start.sh: starting the settings app"
exec streamlit run src/app.py --server.address=0.0.0.0 --server.port=8501 \
    --server.headless=true --browser.gatherUsageStats=false
