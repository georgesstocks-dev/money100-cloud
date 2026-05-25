# MONEY100 V13 Cloud Edition

這是《錢線百分百》自動整理的雲端版：

- GitHub Actions：每天自動跑程式，抓影片畫面、截圖、OCR、抽個股與題材。
- Cloudflare Pages：只負責顯示靜態報告網頁。
- 不吃你的本機 CPU / GPU。
- 不需要 YouTube API key。

> 注意：這是自動化資訊整理，不構成投資建議。YouTube 可能偶爾限制下載或請求，失敗時請隔一段時間重跑 Actions。

## 第一次上線步驟

### 1. 建立 GitHub Repository

1. 到 GitHub 首頁。
2. 按 New repository。
3. Repository name 可填：`money100-cloud`。
4. 想省 GitHub Actions 費用，建議設成 Public。
5. 建立後，把本資料夾所有檔案上傳到 repo。

### 2. 手動跑一次 GitHub Actions

1. 打開 repo 的 Actions 分頁。
2. 選 `Daily Money100 Report`。
3. 按 `Run workflow`。
4. `target_date` 可以空白，系統會抓最近一日的上/中/下集。
5. 如果你要指定日期，填 `YYYYMMDD`，例如 `20260525`。

跑完後，repo 裡的 `public/reports/` 會出現報告 HTML 與 JSON。

### 3. 連接 Cloudflare Pages

1. 到 Cloudflare Dashboard。
2. Workers & Pages → Create application → Pages → Connect to Git。
3. 選這個 GitHub repo。
4. Build command 留空或填：`echo skip build`。
5. Build output directory 填：`public`。
6. 部署後就會得到一個網址。

## 排程時間

`.github/workflows/daily_money100.yml` 預設在 UTC 16:45 跑，也就是台灣時間隔天 00:45。

這樣是為了等《錢線百分百》上集 / 中集 / 下集都上傳後再處理。

## 可調整設定

在 `.github/workflows/daily_money100.yml` 裡可改：

- `OCR_EVERY_SECONDS`: 每幾秒截一張圖，預設 15。
- `OCR_FRAME_WIDTH`: OCR 用畫面寬度，預設 960。
- `OCR_MAX_FRAMES_PER_VIDEO`: 每支影片最多 OCR 幾張圖，預設 260。
- `YTDLP_FORMAT`: 下載影片格式，預設抓 360p 以降低處理時間。

若漏資料較多，可以把：

```yaml
OCR_EVERY_SECONDS: "10"
```

但會跑更久。

若跑太久，可以改：

```yaml
OCR_EVERY_SECONDS: "20"
OCR_MAX_FRAMES_PER_VIDEO: "180"
```

## 資料來源與限制

本專案會嘗試從公開資料來源更新上市/上櫃股票字典，並搭配 `data/stock_aliases_extra.csv` 補充常見別名。若官方 API 或 YouTube 當下回應失敗，報告可能不完整。

