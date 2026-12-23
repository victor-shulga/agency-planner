# agency-planner

A Claude skill that builds a yearly plan for a service company from its own P&L and CRM exports. The plan page and the file headers are in Ukrainian.

![Plan page of an invented agency](docs/plan.png)

1. **Point A is counted, not guessed.** `start.py` reads the exports and counts revenue, fee, churn, client lifetime, cohorts and the conversions of every channel.
2. **Interview.** Claude asks about the goal, channels, offers, team and your own ideas, one topic at a time.
3. **Goal check.** Right after point A Claude says what the goal takes. Once your ideas are in, it says whether the goal is realistic, hard or very hard, and why: growth against your best year, leads, calls and tasks a week, clients at once, what a lead costs.
4. **Plan page.** Forecast by month, the gap to the goal, the metrics the plan stands on (fee, lifetime, LTV, CPL, CAC, payback, conversions, sales cycle), the goal split into quarters, months, weeks and channels, priced ideas, profit formula with scenarios, point A → point B for every metric, hours, people and whether to hire, action plan.
5. **Check.** The build stops when a conversion does not match the CRM and nobody wrote down why. A channel without data brings zero leads into the plan.

![Goal check: verdict, reasons and what it takes](docs/goal.png)

The agency on the screenshots and all its numbers are invented.

## Install

```bash
npx skills add victor-shulga/agency-planner/skills/agency-planner
```

or copy `skills/agency-planner` into `~/.claude/skills/`. Then ask Claude: "покажи приклад плану з agency-planner" or "склади план 2027 для нашої компанії".

## Requirements & integrations

| Integration | Used for | Required? | Auth/setup |
|---|---|---|---|
| Claude Code | reads the exports, runs the interview and the scripts | Yes | none |
| Python 3.9+ | all scripts, standard library only | Yes | none |
| P&L export | revenue by client and month, at least 12 closed months | Yes | any spreadsheet or CSV |
| CRM export | leads, first calls, proposals, won deals by source | Yes | any spreadsheet or CSV |

## Privacy

The scripts run on your machine and make no network calls. Your Claude reads the files you give it. The page holds client names and money: keep `planner-agent/data`, `config`, `state` and `out` out of git and do not publish them.

## License

MIT

By [Victor Shulga](https://victorshulga.com/skills/outbound-agents/agency-planner/), Fractional CRO.
