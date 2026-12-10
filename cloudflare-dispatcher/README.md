# Cloudflare Dispatcher

這個 Worker 定時呼叫 GitHub API。自 2026-12-10 起，追番暫停，Worker 只觸發 `Twitter Monitor`。

## 需要的 GitHub Token

建立 Fine-grained personal access token：

- Repository access：只選 `karustestjp001-dotcom/twitter-discord-bot`
- Permissions：
  - Actions：Read and write
  - Contents：Read-only

## 部署

```bash
cd cloudflare-dispatcher
npm install
npx wrangler login
npx wrangler secret put GITHUB_TOKEN
npx wrangler secret put TRIGGER_SECRET
npx wrangler deploy
```

`GITHUB_TOKEN` 貼上 GitHub fine-grained token。

`TRIGGER_SECRET` 可自行輸入一段長隨機字串，用於手動測試 `/dispatch`。

如果要在觸發 GitHub 失敗時發 Discord 警告，可以額外設定：

```bash
npx wrangler secret put DISCORD_HEALTH_WEBHOOK
```

## 測試

部署後可以先確認健康檢查：

```bash
curl https://twitter-discord-bot-dispatcher.<你的子網域>.workers.dev/health
```

手動觸發：

```bash
curl -X POST "https://twitter-discord-bot-dispatcher.<你的子網域>.workers.dev/dispatch?token=<TRIGGER_SECRET>"
```

Cron 會在每小時第 7 與第 37 分鐘觸發。排程時間未因暫停追番而變更。

## 恢復追番

等使用者明確要求恢復，再重新啟用 GitHub Actions 的 `Bilibili Monitor`，並把 `bilibili-monitor.yml` 加回 Cloudflare 的 `GITHUB_WORKFLOW_IDS`。追番設定和已發集數保留在原處，恢復時不清空進度。
