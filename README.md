<p align="center">
  <a href="https://giriworks.com/revpr"><img src="docs/images/banner.webp" alt="RevPr: code review that reads the repository first. The background is the real code graph of pallets/click, with click.Path and the code that calls and tests it highlighted." width="100%"></a>
</p>

<p align="center">
  <a href="https://giriworks.com/revpr"><b>Live app</b></a> &nbsp;·&nbsp;
  <a href="https://giriworks.com/revpr/r/u-ui8Vti1y7B">Example review</a> &nbsp;·&nbsp;
  <a href="https://giriworks.com/project/11">Project write-up</a> &nbsp;·&nbsp;
  <a href="docs/evals.md">Evaluation</a> &nbsp;·&nbsp;
  <a href="docs/architecture.md">Architecture</a>
</p>

<p align="center">
  <a href="https://github.com/giridhar1103/RevPr_AgenticPrReview/actions/workflows/ci.yml"><img src="https://github.com/giridhar1103/RevPr_AgenticPrReview/actions/workflows/ci.yml/badge.svg" alt="CI status"></a>
  <img src="https://img.shields.io/badge/python-3.12+-0f766e" alt="Python 3.12 or newer">
</p>

RevPr reviews public GitHub pull requests. A diff shows what changed but not who calls it, so
RevPr indexes the repository at the PR's base commit and collects the callers, tests and
usually-edited-together files around each changed function. A model reviews the change against
that evidence. Each finding must point at real lines, and a second model call tries to reject it
before you see it.

Give it a repository link instead and you get an architecture summary, the riskiest files, and a
box for asking questions about the code.

<a href="https://giriworks.com/revpr"><img src="docs/images/landing.webp" alt="RevPr landing page with a box for pasting a pull request link" width="100%"></a>

## A bug it found

Reviewing [encode/httpx](https://giriworks.com/revpr/r/u-ui8Vti1y7B), RevPr flagged a one-line
helper that strips quotes and assumes its input is never empty:

```python
def unquote(value: str) -> str:
    return value[1:-1] if value[0] == value[-1] == '"' else value
```

<img src="docs/images/finding-httpx.webp" alt="The finding in RevPr: unquote() raises IndexError on empty string input, with the verifier's note and the cited source lines" width="100%">

The Digest auth parser calls this helper on values sent by the server. It reproduces on httpx
0.28.1: a 401 response with an empty `opaque=` field makes the client raise `IndexError` instead of
httpx's own `ProtocolError`.

The explanation is not perfect. It also blames `URL.username`, which uses a different `unquote`
from the standard library and is not affected. The bug is real, but the text still needs a reader.

## What a review looks like

<a href="https://giriworks.com/revpr/r/H_0IXWznrICT"><img src="docs/images/pr-review.webp" alt="Review of pallets/click pull request 3860 with a summary, a risk level and one confirmed finding" width="100%"></a>

This is [pallets/click #3860](https://giriworks.com/revpr/r/H_0IXWznrICT). One finding was
confirmed and one was rejected. Rejected findings stay on the page with the verifier's reason.

While a review runs, the page shows each stage, the evidence as it arrives and the time spent.
Below is the recorded run of [click #3858](https://giriworks.com/revpr/r/QpwVM8Wfu0uH), played at
three times its real speed. It took 44 seconds.

<img src="docs/images/run-replay.webp" alt="Replay of a review: the repository is indexed, evidence is found, the model reviews and the verifier checks the result" width="100%">

A repository review ranks files by how often they change and how complex they are, then lists
files that change together without importing each other.

<img src="docs/images/repo-hotspots.webp" alt="Hotspot table for encode/httpx, led by _models.py and _client.py" width="100%">
<img src="docs/images/repo-coupling.webp" alt="Hidden coupling and test gaps found in encode/httpx" width="100%">

<details>
<summary>On a phone</summary>
<br>
<img src="docs/images/mobile.webp" alt="Three phone screens: the landing page, a review summary and a finding" width="100%">
</details>

## How it works

<img src="docs/images/architecture.webp" alt="Architecture: browser, FastAPI and a SQLite job queue feed a worker that fetches, indexes, gathers evidence, reviews, grounds and verifies" width="100%">

- **Index.** Tree-sitter parses 15 grammars into functions, classes and chunks. RevPr links calls,
  imports, inheritance and tests into a graph, and reads the last 1,000 commits for files that
  change together.
- **Gather evidence.** Callers, callees, tests and co-changed files come from the graph. Four
  searches (BM25, vectors, symbol names and graph neighbours) are merged with reciprocal rank
  fusion and reordered by a small cross-encoder on CPU.
- **Review.** The model sees the diff, the numbered evidence and `ruff` output. It can ask for more
  context twice, using search, callers, callees, tests, history and file reads.
- **Check.** Code drops findings whose lines or evidence do not exist. The verifier then confirms or
  rejects the rest.

Repositories are treated as hostile input. Clones run with hooks, submodules, symlinks and local
transports turned off, nothing from the repository is executed, and its text reaches the model
marked as untrusted data.

The hosted app uses Claude Sonnet 5.6 for both the reviewer and the verifier. Models are set per role
in a config file.

## Results

<img src="docs/images/results.webp" alt="21 of 24 re-introduced bugs caught, and file recall for four retrieval setups: reranking reaches 59 percent in the top 5 and 70 percent in the top 10" width="100%">

**Catching bugs.** 24 real single-file fixes from SWE-bench Lite, two from each of 12 Python
projects, were reversed to put the bug back. Each reversed change went through the same review code
as a live PR.

| Measure | Result |
|---|---|
| Bug caught by a verified finding | 21 of 24 (87.5%) |
| Bug caught before verification | 22 of 24 (91.7%) |
| Verified findings away from the bug | 1 across 24 reviews |
| Caught in all three repeat runs | 7 of 10 tasks |
| Mean model cost, median time | $0.054, 50 s |

**Finding the right code.** On 120 SWE-bench Lite tasks, retrieval got only the issue text and had
to find the files the real fix changed. Vector search was left out of this test because embedding
all those repositories on a CPU takes too long, so its contribution is not measured yet.

Both runs are from September 2026, with the reviewer on Claude Sonnet 5. [docs/evals.md](docs/evals.md) has the full tables, the setup
and an earlier benchmark run that turned out to be flawed.

## Limits

- The 24 benchmark bugs are public, so the model may have seen the fixes in training.
- Results vary between runs. Three of the ten repeated bugs were missed at least once.
- The call graph is built from names. Dynamic dispatch and common method names can be missed or
  linked to the wrong function.
- Static analysis covers Python only.
- The hosted app takes public repositories up to about 146 MB and 5,000 source files, and PRs up to
  50 files or 3,000 changed lines. It runs one review at a time and never posts to GitHub.

## Run it

You need Python 3.12, git and access to a model. The first review downloads the embedding and
reranking models.

```bash
git clone https://github.com/giridhar1103/RevPr_AgenticPrReview.git
cd RevPr_AgenticPrReview
python3 -m venv venv
venv/bin/pip install -e ".[dev]" -c requirements.lock
```

Create `providers.json` in the project root (it is ignored by git). Model calls go
through LangChain. Use type `anthropic` for the Claude API, or `openai` for the OpenAI API and, with a
`base_url`, any compatible endpoint. Name the environment variable that holds the key.

```json
{
  "providers": {
    "main": {"type": "anthropic", "model": "claude-sonnet-5-6", "api_key_env": "ANTHROPIC_API_KEY"}
  },
  "roles": {"default": "main"}
}
```

Start the API and the worker in two terminals. The worker needs the API key.

```bash
venv/bin/uvicorn revpr.api:app --port 8020
```

```bash
export ANTHROPIC_API_KEY=...
venv/bin/python -m revpr.worker
```

Then ask for a review and read the result with the `job_id` it returns:

```bash
curl -X POST localhost:8020/review/pr -H 'Content-Type: application/json' \
  -d '{"url": "https://github.com/pallets/click/pull/3858"}'
curl localhost:8020/jobs/JOB_ID
```

`GITHUB_TOKEN` raises GitHub's rate limit. `QDRANT_URL` and `QDRANT_API_KEY` move vector search to
Qdrant; without them it uses the vectors stored in SQLite. Tracing goes to Arize Phoenix at
`REVPR_PHOENIX`, and reviews still run if nothing is listening there. The other settings are in
[revpr/config.py](revpr/config.py). This repository holds
the backend; the web interface is part of [giriworks.com](https://giriworks.com).

### Tests

```bash
venv/bin/pytest
venv/bin/ruff check revpr evals tests --select E9,F,B
```

The tests cover parsing, the graph, diff mapping, URL checks and retrieval on a small sample
repository. They need no model or API key. The first run downloads the Tree-sitter grammars. CI
runs them on every push.

## Find your way around

| Path | Contents |
|---|---|
| [`revpr/indexer.py`](revpr/indexer.py), [`parsing.py`](revpr/parsing.py), [`graph.py`](revpr/graph.py), [`history.py`](revpr/history.py) | Building the index |
| [`revpr/retrieval.py`](revpr/retrieval.py), [`embed.py`](revpr/embed.py), [`vectorstore.py`](revpr/vectorstore.py) | Search, fusion and reranking |
| [`revpr/review/`](revpr/review) | PR review, repository review, questions, grounding and verification |
| [`revpr/api.py`](revpr/api.py), [`jobs.py`](revpr/jobs.py), [`worker.py`](revpr/worker.py) | HTTP API, queue and worker |
| [`evals/`](evals) | Retrieval test and bug benchmark |
| [`docs/adr/`](docs/adr) | Twelve short design decisions with their reasons |
| [`docs/research/`](docs/research) | Notes on 277 sources about code retrieval and review |

Built with Python, Tree-sitter, SQLite FTS5, Qdrant, ONNX Runtime (FastEmbed), FastAPI,
OpenTelemetry and Arize Phoenix.
