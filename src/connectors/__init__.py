"""One module per external service. Connectors know how to talk to their service (auth, endpoints, retries, prices)
and nothing about the database or the pipeline."""
from connectors import brightdata, oxylabs

# The providers that collect AI answers, by the name stored in runs.provider. Which of them run: config.PROVIDERS.
PROVIDERS = {"oxylabs": oxylabs, "brightdata": brightdata}
