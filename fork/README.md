# Fork workflows

These files run in `zylxjtu/kubernetes`, on its default branch `copilot-setup`, which is upstream plus these files.
They are versioned here and copied there by hand.

| File | Role |
|---|---|
| [`copilot-setup-steps.yml`](.github/workflows/copilot-setup-steps.yml) | Prepares the Copilot coding agent's environment: the Go version pinned in `sigwin-ci-base` |
| [`sigwin-prow-verify.yml`](.github/workflows/sigwin-prow-verify.yml) | Runs [`prow_verify.py`](../.github/scripts/prow_verify.py) from this repository to verify Copilot PRs with the upstream Windows presubmits |

Copy a changed file with:

```bash
f=.github/workflows/sigwin-prow-verify.yml
sha=$(gh api "repos/zylxjtu/kubernetes/contents/$f?ref=copilot-setup" --jq .sha 2>/dev/null)
gh api -X PUT "repos/zylxjtu/kubernetes/contents/$f" -f branch=copilot-setup -f message="Update $(basename $f)" \
  -f content="$(base64 -w0 fork/$f)" ${sha:+-f sha="$sha"}
```
