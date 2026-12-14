# factenv-sdk

Python client for the factenv grading service. Full guide: [docs/SDK.md](docs/SDK.md). Result fields: [docs/RESULT_SCHEMA.md](docs/RESULT_SCHEMA.md).

```python
from factenv_sdk import FactEnv
env = FactEnv("https://<service>", token="<your token>")   # or FACTENV_URL / FACTENV_TOKEN
ep = env.reset("vat-invoice-builder")                      # ep.prompt -> your coding agent
r = env.grade("./workdir", episode_id=ep.episode_id)
print(r.reward, r.facts["fields_wrong"])
```

Command line: `factenv --help`. Acceptance test of a deployment: `factenv-driver`.

## Install

```bash
pip install "git+https://github.com/joweeba/factenv-sdk.git"
```

Python 3.9+; the only dependency is `httpx`. You need the service URL and a token from the service operator.

## Develop

```bash
pip install -e ".[test]" && pytest
```

## License

MIT. See [LICENSE](LICENSE).
