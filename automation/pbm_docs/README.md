# PBM documentation pilot

This worker ports the [PCSM documentation workflow and quality checks](https://github.com/percona/pcsm-docs/tree/42e33ef3580c3b4690d5bd961e2d1593e41e2a33/automation/pcsm_docs) to Percona Backup for MongoDB. The implementation repository is [percona/percona-backup-mongodb](https://github.com/percona/percona-backup-mongodb). The rollout plan and PCSM setup reference cover the Jira and GitHub ownership. [Rollout plan](https://chatgpt.com/space/page_29fd757a550c8191bd87ba74bd2cfa26) · [PCSM-417](https://perconadev.atlassian.net/browse/PCSM-417)

## Configure the controlled pilot

Leave the Jira automation rule disabled. The workflow has no automatic Jira trigger. Dispatch it manually from `main` with a captured, genuine transition from an allowlisted PBM issue carrying the `doc_automation` label. Configure the test board and filter with IT. [Test board request](https://perconadev.atlassian.net/browse/PCSM-431)

| Repository variable | Pilot value |
| --- | --- |
| `PBM_PILOT_BOARD_ID` | IT-confirmed ID of the test board. |
| `PBM_BOARD_FILTER_ID` | Saved filter ID for that board. The worker confirms the association in Jira. |
| `PBM_PILOT_STATUSES` | JSON object mapping IT-confirmed Jira destination status IDs to exact names. Include only the approved QA and documentation transitions. |
| `PBM_NEEDS_DOC_FIELD_ID` | IT-confirmed `customfield_…` for **Needs Doc**. |
| `PBM_NEEDS_DOC_YES_OPTION_ID` | Jira option ID for **Yes**. |
| `PBM_PILOT_ISSUES` | Comma- or space-separated issue keys approved for the test. |
| `PBM_RELEASE_BRANCHES` | JSON object mapping exact Jira Fix version names to prepared docs branches. For example, after verifying the Jira name and branch, use `{"2.18.0":"Release_Branch_2.18.0"}`. |
| `PBM_DOCS_PILOT_ENABLED` | Leave unset during setup. Set to `true` only for approved manual write tests. The Jira rule stays disabled during those tests. |
| `PBM_DOCS_APP_ID` | GitHub App ID for the repo-scoped writer. |
| `PBM_DOCS_MODEL` | Approved OpenAI Responses API model with structured output support. |
| `PBM_EDITORIAL_ENABLED` | Optional Claude review. Leave unset until its pilot is approved. |
| `PBM_EDITORIAL_AUTO_APPLY` | Optional automatic wording corrections on an eligible new standalone draft. Leave unset for comment-only review. |

Store `PBM_JIRA_EMAIL` and `PBM_JIRA_API_TOKEN` as repository secrets for the Jira service account. It needs test board and filter access, issue and changelog reads, Development evidence, and permission to write remote links. Store the app key as `PBM_DOCS_APP_PRIVATE_KEY`. The app needs Contents and Pull requests write access on this repo for branches, drafts and outcome comments. Configure `PBM_OPENAI_API_KEY` for draft generation. If needed, set `PBM_SOURCE_TOKEN` for read-only GitHub access to public implementation evidence and `ANTHROPIC_API_KEY` for the optional editorial workflow. Never place credentials in a captured event.

Render `jira-event.json.template` from the actual Jira transition. Substitute the test board ID as a JSON number and preserve the original event ID and timestamp when replaying the event. Use `jira-dispatch.json.template` as the request envelope. The worker checks the board filter, PBM project, label, ticket allowlist, Needs Doc option, current status, latest status history, and the release branch. It requires one mapped Fix version and an existing docs branch.

## Test generation, reuse and recovery

1. Run the credential-free tests with `python -m unittest discover -s automation/pbm_docs -p 'test_*.py'`. The draft PR also runs this command.
2. From **Actions → PBM documentation pilot**, choose `validate` with a real captured test transition. Validate both approved destination statuses. Check that an unlisted ticket, an absent pilot label, Needs Doc set to No, a stale transition, or an unmapped Fix version is rejected. Validation performs no writes.
3. With pilot writes approved, manually dispatch `process`. Test an implementation-backed change and a well-specified `[Doc]` editorial ticket without an implementation PR. Verify the draft, mapped base, source map, first-draft commit, and Jira backlink.
4. Test an existing open PR with the same ticket and base. A PBM title can use `[Doc] PBM-123: …` or `PBM-123 [Doc] …`. An unmarked manual title must start with the exact ticket key and change only docs files and approved navigation or variable files. Confirm reuse without a duplicate. Test closed-unmerged, merged and wrong-base PRs. An eligible ticket with only those matches may get a new draft. A fresh GitHub read checks status and destination before and after backlink verification.
5. Replay a processed event with its original payload. Confirm no duplicate PR, backlink, comment, or delivery metric. Exercise a failed backlink and resume against the same open PR. For uncertain GitHub publication or checkpoint writes, inspect the existing PR and state before retrying. Keep the Jira rule disabled after the pilot.

The worker allows the `wontfix` and `pbm-docs-ignore-existing` labels to exclude a candidate. It records checkpoints on `automation/pbm-event-state` and serializes writes per ticket. State should contain opaque identifiers, flags, timing and public PR URLs. Use the Actions summary for the current checkpoint or blocker. If a lock is retained for manual reconciliation, pause pilot writes and inspect the recorded state, lock SHA, PR and Jira link before changing any ref. [PCSM recovery reference](https://github.com/percona/pcsm-docs/blob/42e33ef3580c3b4690d5bd961e2d1593e41e2a33/automation/pcsm_docs/README.md)

## Draft validation and review

The worker collects Jira requirements and comments, Development-linked implementation PRs and commits, and the revision-pinned PBM README and other relevant sources. It uses the selected release tag when available and identifies gaps that need developer confirmation. A Jira Fix version alone does not establish release availability.

Each draft has an evidence-backed first pass, a Pass 2 revision, and a final coverage audit. The audit checks CLI and configuration, backup or restore scope, storage and credentials, prerequisites, supported versions, and recovery where relevant. The worker checks new shell and JSON examples, uses Vale with committed styles, runs strict MkDocs before and after the edit in a credential-free container, and checks for new broken relative links or anchors. Very large changes can produce a linked continuation draft.

Score the original commit listed in the PR before editorial or human edits. Engineering records technical checks against **95% with zero critical errors**. Documentation records editorial checks against **80%**. Use the PR scorecard and `python automation/pbm_docs/quality.py < reviews.json` for the existing PCSM scoring method, adapted to PBM tickets. Review JSON uses `ticket`, `draft_sha`, a `technical` array of `pass`, `fail` or `unknown`, a Boolean `critical_failure`, and five Boolean `editorial` criteria listed in the scorecard. This score is a human assessment.

Claude editorial review is optional and non-blocking. When enabled, it can review verified new drafts. Automatic application has a separate opt-in and uses a scoped App token, the expected original head, source evidence, repository checks, and a verified unchanged head at commit time. Otherwise the review updates a single feedback comment. Human review remains required.

## Measure delivery by path

Successful deliveries emit a `PBM_DELIVERY` JSON entry in the worker log and a matching Actions summary after open PR and backlink readback. Use the Actions run and attempt when aggregating records.

| Path | What to report |
| --- | --- |
| `draft_generation` | Count of new drafts by event, worker seconds through verified delivery, Jira transition-to-delivery seconds, and generation work seconds when available. |
| `open_pr_reuse` | Count of reuse events, worker seconds through verified delivery, and Jira transition-to-delivery seconds. |
| `reuse_after_generation` | Existing PR appeared while drafting. Count it separately so generation work does not enter the reuse latency cohort. |

Report counts, median and p90 separately for generation and reuse. Keep resumed attempts and failures visible. Transition time includes queue and retry delays. Worker time covers the reporting attempt. Exclude validation runs, completed-event replays and PR checks from both cohorts. Record stopped events from the Actions summary. A closed-unmerged PR and its stale backlink count as zero deliveries.
