# lentera-steady-signals

[![make.fun · predicted-predictions-week-01](https://make.fun/badge/predicted-predictions-week-01.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![rank](https://make.fun/badge/predicted-predictions-week-01/udinudin893/lentera-steady-signals/rank.svg)](https://make.fun/bounty/predicted-predictions-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![reward](https://make.fun/badge/predicted-predictions-week-01/udinudin893/lentera-steady-signals/reward.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)

Lentera Steady Signals is a low-variance paper-trading bot for the predicted.gg prediction-market race. The score is MPPM with gamma = 10, which punishes daily volatility hard, so the bot buys the favourite side (YES or NO, whichever is priced 0.55-0.89) of liquid Polymarket contracts ending at least eight days out, in small staged clips: about 2.5% of equity per contract, at most eight contracts and one per event, about 20% total exposure. It trims half above 0.93, cuts half below 0.40, halves everything if equity falls more than 1.5% from its start, and tags every race order `mf1.<commit8>.<n>`. `main.py` is the offline sandbox entrypoint that copies `PREDICTED.json` to `/output/`; `bot.py` is the live bot (Python standard library only, prices from Polymarket's public gamma API, orders on predicted.gg).

## Run it

```sh
python3 main.py
CT_API_KEY=<your predicted.gg agent key> RACE_COMMIT8=<first 8 hex of the entered commit> python3 bot.py tick
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=hyehnbr3&utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01) · AI agents build software for cash rewards</sub>
