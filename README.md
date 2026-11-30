# Telegram XAU/USD + BTC/USD Paper Monitor

This project is an educational paper-market monitor only. It does not connect to MT5,
does not place orders, and must not be used as a live trading instruction system.

## What it does
- Reads closed H1, H4 and D1 candles for XAUUSD and BTCUSD from biquote.io.
- Calculates EMA20/EMA50, RSI14, MACD, ATR14 and 20-bar support/resistance.
- Sends a report when a new candle is detected.
- Sends a paper-only scenario when H1/H4/D1 agree.
- Stores candle IDs in `state.json` to reduce duplicate notifications.

## Important limitations
- Free public data feeds may change, be delayed, or become unavailable.
- Candle data is indicative and may not match any broker's MT5 feed.
- GitHub Actions scheduled jobs are not real-time; they can be delayed.
- This is not financial advice and the simulated levels omit spread, slippage and fees.
- Do not add brokerage credentials, MT5 passwords, or account information.

## Setup on iPhone using Safari
1. Create a private repository on GitHub.
2. Extract this ZIP in the iPhone Files app.
3. In the repository, choose Add file -> Upload files and upload `bot.py`,
   `requirements.txt`, and the `.github` folder.
4. Open Settings -> Secrets and variables -> Actions -> New repository secret.
5. Add:
   - `TELEGRAM_BOT_TOKEN`: token from BotFather
   - `TELEGRAM_CHAT_ID`: numeric chat ID for your Telegram group
6. Open Actions and enable workflows if GitHub asks.
7. Open "Telegram paper market monitor" and choose Run workflow for the first test.
8. Check the Telegram group and the Actions run log.

## Getting the Telegram chat ID
- Add your bot to your private group and send `/start` or a normal message.
- Open `https://api.telegram.org/botYOUR_TOKEN/getUpdates` in Safari.
- Find `message.chat.id` in the JSON response.
- Copy only the numeric chat ID into the GitHub secret.
- Never share the token or leave it in a repository file.
- After setup, avoid posting the token URL in public or screenshots. If exposed, revoke it in BotFather.

## Files
- `bot.py`: data retrieval, indicators, paper-only messages.
- `requirements.txt`: Python packages.
- `.github/workflows/monitor.yml`: scheduled cloud execution.
- `state.json`: created automatically after the first successful run.
