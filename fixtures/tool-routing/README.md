# Tool routing fixtures

To keep requests small, the Desk sends the model the core tool groups plus the groups whose trigger words appear in
the user's latest messages (`engine/desk_engine/agent/context.py`: `TRIGGERS`, `select_groups`). A needed group the
words miss costs a round trip, because the model has to ask for it with `more_tools`. A group added for nothing
costs its tool definitions on every call. The messages here measure both.

```
fixtures/tool-routing/
    messages.csv      invented user messages, each with the groups it needs
    baseline.json     recall and precision per group when the test was added, and how many messages missed a group
```

`engine/tests/test_tool_routing.py` routes every message on each build, prints recall and precision per group,
and fails if any figure falls below `baseline.json`:

```bash
cd engine && python -m unittest tests.test_tool_routing -v
```

## messages.csv

| column | what it holds |
|---|---|
| `id` | `<number>-<language>`. The same number in every language is the same request. |
| `language` | `en`, `ar`, `es` or `fr` |
| `message` | the first message of a conversation, as a person would type it |
| `groups` | the groups the message needs, separated by spaces, or empty when it needs none |

There are 50 requests, each written in all four languages as a speaker of that language would put it (not word for
word), so the languages can be compared on the same requests.

## How a message is labelled

Label a message with **the groups whose tools a correct answer needs, beyond the core**. The core groups
(`finance`, `knowledge`, `memory`, `skills`, `meta`, `mcp`) are sent with every call and are never labels. The
groups that can be labels are those in `GROUP_HELP`:

| group | label it when the answer needs |
|---|---|
| `files` | a workbook or report created, or the user's own Excel or Word file read or edited |
| `google` | Gmail (search, read, draft, send, attachments) or Google Drive |
| `data` | an imported dataset queried (an uploaded or imported spreadsheet, synced accounting data) |
| `accounting` | the connected accounting system: its reports, its invoices and bills one by one, a sync |
| `analysis` | the KPI scorecard or one KPI, a forecast set by the finance lead, the 13-week cash forecast, the month-end close |
| `costcentres` | cost centres or projects: their cost, budget and lines |
| `workflows` | workflows listed or run, or webhook deliveries |
| `collaboration` | a message to a colleague in the workspace |

Label by what the answer needs, not by the words in the message:

- **Core tools answer many money questions.** The profit and loss, balance sheet and cash flow from the general
  ledger, cash runway, what customers owe at a month end, bank reconciliation, ledger entries and anomalies,
  profit drivers and every calculator are core. "How long until the money runs out?" needs no group, even
  though "runs out" brings in `costcentres`.
- **A message may need two groups**, such as "Put the KPI scorecard in an Excel workbook" (`analysis files`).
- **Leave out a message whose label you would argue about.** The set measures the router, not the labeller.

## Adding messages

Add the request in all four languages if you can, under a new number. A request in fewer languages is still
welcome. Run the test. The new messages change the figures, so record the new ones in `baseline.json` and in
`docs/COSTS.md`, and say in the pull request why they changed.

**Invented messages only.** Nothing from a real conversation, and no real names of customers, suppliers or people.
