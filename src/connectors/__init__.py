"""One module per external service. Connectors know how to talk to their service (auth, endpoints, retries)
and nothing about the database or the pipeline."""
from connectors import brightdata, oxylabs

# The providers that collect AI answers, by the name stored in collections.provider. Which of them run: config.PROVIDERS.
PROVIDERS = {"oxylabs": oxylabs, "brightdata": brightdata}
