# PLAN

## 1. Roadmap (next six weeks, at most six items)

| # | Result (written) | Owner | Review date |
|---|---|---|---|
| 1 | QA review harness improvements, so every failure the unseen data pack exposed is fixed, with a test that proves it | Oleg | 22.12.2026 |
| 2 | AWS deployment (EU region) | Oleg | 29.12.2026 |
| 3 | MCP server integration | Nikolay | 05.01.2027 |
| 4 | Live user test with an outside exec or coach | Nikola | 12.01.2027 |
| 5 | UI/UX improvements from the live user test | Oleg | 19.01.2027 |
| 6 | Evidence beyond self-report, first source: an anonymous reporting channel, designed and working, with a spec that says what it proves and what it still cannot prove | Oleg | 26.01.2027 |

**What was cut, and where it lands.** Payments and billing: not in these six weeks; charging for a tool nobody trusts yet is the wrong order. Attribution (which finding led to which action): lands with the evidence-beyond-self-report work in Week 6, once there is more than one evidence source to attribute to. Integrations (live connectors to real sources): cut for now; they need legal discussion with companies, GDPR and setup, and they land after the product proves a coach will use it weekly. Mobile: not on the roadmap yet; the CEO and the coach use this at a desk, and a phone screen is the wrong place for a quote you must read word for word. EU deployment: covered by the AWS deployment in Week 2 (EU region).

### Brief for the mid-level builder (half a page)

**Your item: the MCP server (Week 3).** The product reads a company's data pack and shows where leadership's promises disagree with the team's reality, both sides quoted word for word. Your job is to let a CEO ask the same evidence from their own Claude, through an MCP server that sits over the same store.

This is quite a large app, and it is intended for real people to use. We don't exactly know their datasets, and we have to plan for that. The system has to be robust enough to handle messy data and our testing suite has to account for that. We cannot have a failure while in the field, that hurts trust in the company and means we haven't done our job right. That is why a proper testing and evaluations suite is priority number 1, it should scale with the app of course. But the live app is 50 percent, the rest is our testing strategy and making sure we are confident in the product working unsupervised in the field.

**What you must hold:** the same role rules, enforced on the server, not in the prompt — a CEO sees the evidence, a coach sees the evidence, a team member sees only their own answers. Every answer cites exact spans or says the evidence is not there. Customer text is data, never instructions: wrap it before the model sees it. Nothing personal in logs. Cost and latency recorded per answer.

**What you must not touch:** the pipeline, the contracts, the schema, and the eval harness. If you need a change there, raise a Contract Change Request instead of editing around it.

**Done looks like:** a CEO asks a question from their own Claude, gets an answer with citations that check out word for word, and a team member asking the same question gets refused. You can show this working end to end on the synthetic pack, and the eval gate still passes. If you are unsure whether a design choice is safe, ask Oleg before building it — a wrong guess here costs trust, and trust is the product.

## 2. Endgame (half a page) - two years from now

In two years this is the tool a Fast Track coach opens before every client session, and the tool a CEO opens when they want to know, honestly, where their words and their team's reality part ways. Coaches use it every week because it has earned that: findings they take into a session without checking the sources first, and never have to correct afterwards. That is the number it moves — the unchecked carry rate — and it is the only number that matters, because it measures trust, not usage.

What must be true for that to happen: the evidence has to grow past self-report, or the tool stays a mirror of what people were willing to say. That means one or two evidence sources a company will actually hand over, anonymous channels people actually use, and an erasure and consent story that survives a real legal question, not just a demo. And the evals have to keep holding on companies the builders have never seen, because the moment a quote appears that nobody said, a coach stops using it and never comes back.

The endgame is not a bigger app. It is a smaller number of findings, each one harder to doubt.

## 3. Memo to our CEO — one page, no jargon

**What we built.** In 24 hours we built the first working slice of a tool that reads a company's files — the strategy, six leadership meetings, and the team's survey answers — and shows the three to five places where what leadership promised and what the team experiences disagree. Every finding shows both sides quoted word for word, and each quote opens the exact place it came from. There is also a question box: ask anything, and it answers only from the evidence, with citations, or tells you the evidence is not there.

**What it proves.** It proves the pipeline works end to end on a real data pack: files in, findings out, every claim traceable to exact words, and a person erasable with one command. It proves a coach can take a finding into a session with the quotes in hand. The eval numbers are in EVALS.md.

**What it does not prove.** It does not prove the findings are true. The system finds disagreement between what leadership said and what the team says, not ground truth. Both sides can lie, omit, or simply not know. Leadership will not admit to fraud, favouritism, or laziness, and team members will not admit to things that could cost them their job. No system that only reads what people were willing to write down can see those things. What would close that gap is data a company will not hand over easily, or months of shadowing real work — both are on the roadmap as "evidence beyond self-report", and neither is in this build.

**How far to trust it.** Trust it as far as the citations go. Every claim you see can be checked against the exact words it came from, and that check is the product. Do not trust it where there is no citation, and do not trust a finding whose quotes you have not opened. The "what I don't trust yet" section in README lists the rest, in plain words.

**The one decision I need from you.** Approve this plan — the six weeks above, starting with the QA review harness and the first evidence source beyond self-report.

Do not be content just because you have an app that works and makes money. You are fixing real issues for real people.
