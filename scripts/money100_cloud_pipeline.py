from __future__ import annotations

import csv
import html
import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Dict, Iterable, List, Tuple

import requests
from PIL import Image, ImageOps, ImageFilter
import pytesseract
from yt_dlp import YoutubeDL

ROOT = Path(__file__).resolve().parents[1]
TMP = ROOT / ".tmp_money100"
PUBLIC = ROOT / "public"
REPORTS = PUBLIC / "reports"
DATA = ROOT / "data"
LOG_DIR = DATA / "logs"
TRANSCRIPTS = DATA / "ocr_text"
STOCKS_PATH = DATA / "stocks_tw_generated.csv"

PROGRAM_RE = re.compile(r"【錢線百分百】(?P<date>\d{8})完整版\((?P<part>上集|中集|下集)\)")
PART_ORDER = {"上集": 1, "中集": 2, "下集": 3}

THEME_KEYWORDS = [
    "AI", "AI伺服器", "伺服器", "GB200", "Blackwell", "CoWoS", "先進封裝", "半導體", "晶圓代工",
    "封測", "IC設計", "散熱", "水冷", "液冷", "電源", "電力", "重電", "變壓器", "UPS", "BBU",
    "機器人", "人形機器人", "玻璃基板", "PCB", "CCL", "ABF", "被動元件", "MLCC", "航運",
    "貨櫃", "散裝", "金融", "營建", "軍工", "無人機", "生技", "觀光", "車用", "矽光子", "光通訊",
    "蘋概", "美光", "記憶體", "DRAM", "NAND", "面板", "低軌衛星", "綠能", "儲能", "光電",
]

COMMON_FALSE_POSITIVES = {
    "台股", "美股", "權值股", "股票", "個股", "漲停", "跌停", "上集", "中集", "下集", "非凡", "新聞",
    "完整版", "主持", "來賓", "今天", "明天", "昨日", "法人", "外資", "投信", "自營商", "產業",
}

@dataclass
class EpisodeVideo:
    video_id: str
    url: str
    title: str
    date: str
    part: str

@dataclass
class Stock:
    code: str
    name: str
    industry: str
    aliases: List[str]


def log(msg: str) -> None:
    print(msg, flush=True)


def ensure_dirs() -> None:
    for p in [TMP, REPORTS, LOG_DIR, TRANSCRIPTS, DATA]:
        p.mkdir(parents=True, exist_ok=True)


def run(cmd: List[str], *, check: bool = True) -> subprocess.CompletedProcess:
    log("$ " + " ".join(cmd))
    return subprocess.run(cmd, check=check, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def fetch_json(url: str, timeout: int = 30):
    resp = requests.get(url, timeout=timeout, headers={"User-Agent": "Mozilla/5.0 Money100Cloud/1.0"})
    resp.raise_for_status()
    return resp.json()


def normalize_stock_record(row: dict, market: str) -> Stock | None:
    code = str(row.get("公司代號") or row.get("有價證券代號") or row.get("Code") or "").strip()
    name = str(row.get("公司簡稱") or row.get("證券簡稱") or row.get("公司名稱") or row.get("Name") or "").strip()
    industry = str(row.get("產業別") or row.get("產業別代碼") or row.get("Industry") or "").strip()
    if not re.fullmatch(r"\d{4}", code):
        return None
    if not name or name in COMMON_FALSE_POSITIVES:
        return None
    aliases = [name]
    full_name = str(row.get("公司名稱") or "").strip()
    if full_name and full_name != name:
        aliases.append(full_name)
    # Remove common suffixes for an extra alias, but keep it conservative.
    short = re.sub(r"(股份有限公司|有限公司|科技|電子|半導體|精密|工業|控股|投資控股)$", "", full_name or name)
    if short and len(short) >= 2 and short not in aliases:
        aliases.append(short)
    return Stock(code=code, name=name, industry=industry or market, aliases=aliases)


def load_extra_aliases() -> Dict[str, List[Tuple[str, str]]]:
    path = DATA / "stock_aliases_extra.csv"
    extras: Dict[str, List[Tuple[str, str]]] = defaultdict(list)
    if not path.exists():
        return extras
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            code = (row.get("code") or "").strip()
            alias = (row.get("alias") or "").strip()
            theme = (row.get("theme") or "").strip()
            if code and alias:
                extras[code].append((alias, theme))
    return extras


def build_stock_dictionary() -> List[Stock]:
    """Fetch TWSE/TPEx stock dictionaries. Falls back to bundled aliases if public APIs fail."""
    stocks_by_code: Dict[str, Stock] = {}
    sources = [
        ("上市", "https://openapi.twse.com.tw/v1/opendata/t187ap03_L"),
        # TPEx endpoint names can change; keep several candidates and ignore failures.
        ("上櫃", "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O"),
        ("上櫃", "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_company"),
    ]
    for market, url in sources:
        try:
            rows = fetch_json(url)
            if isinstance(rows, dict):
                rows = rows.get("data") or rows.get("items") or []
            count = 0
            for row in rows:
                if not isinstance(row, dict):
                    continue
                s = normalize_stock_record(row, market)
                if s:
                    stocks_by_code[s.code] = s
                    count += 1
            log(f"[stocks] {market} source loaded: {count} records from {url}")
        except Exception as e:
            log(f"[stocks] source failed: {url} :: {e}")

    extras = load_extra_aliases()
    for code, alias_theme_pairs in extras.items():
        if code not in stocks_by_code:
            # Minimal fallback when official API did not load this stock.
            name = alias_theme_pairs[0][0]
            industry = alias_theme_pairs[0][1] or "自訂"
            stocks_by_code[code] = Stock(code=code, name=name, industry=industry, aliases=[name])
        for alias, theme in alias_theme_pairs:
            if alias not in stocks_by_code[code].aliases:
                stocks_by_code[code].aliases.append(alias)
            if theme and (not stocks_by_code[code].industry or stocks_by_code[code].industry in {"上市", "上櫃", "自訂"}):
                stocks_by_code[code].industry = theme

    stocks = sorted(stocks_by_code.values(), key=lambda s: s.code)
    with STOCKS_PATH.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["code", "name", "industry", "aliases"])
        for s in stocks:
            writer.writerow([s.code, s.name, s.industry, "|".join(dict.fromkeys(s.aliases))])
    log(f"[stocks] total dictionary size: {len(stocks)}")
    return stocks


def get_videos_from_channel(channel_url: str) -> List[EpisodeVideo]:
    max_scan = int(os.getenv("MAX_CHANNEL_SCAN", "18"))
    ydl_opts = {
        "quiet": True,
        "extract_flat": True,
        "playlistend": max_scan,
        "skip_download": True,
        "ignoreerrors": True,
    }
    videos: List[EpisodeVideo] = []
    with YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(channel_url, download=False)
    entries = (info or {}).get("entries") or []
    for entry in entries:
        if not entry:
            continue
        title = entry.get("title") or ""
        m = PROGRAM_RE.search(title)
        if not m:
            continue
        vid = entry.get("id") or entry.get("url")
        if not vid:
            continue
        video_id = vid[-11:] if len(vid) > 11 else vid
        videos.append(EpisodeVideo(
            video_id=video_id,
            url=f"https://www.youtube.com/watch?v={video_id}",
            title=title,
            date=m.group("date"),
            part=m.group("part"),
        ))
    return videos


def select_target_videos(videos: List[EpisodeVideo]) -> List[EpisodeVideo]:
    target_date = (os.getenv("MONEY100_TARGET_DATE") or "").strip()
    if target_date:
        selected = [v for v in videos if v.date == target_date]
    else:
        if not videos:
            return []
        latest_date = max(v.date for v in videos)
        selected = [v for v in videos if v.date == latest_date]
    return sorted(selected, key=lambda v: PART_ORDER.get(v.part, 99))


def download_video(video: EpisodeVideo) -> Path:
    video_dir = TMP / "videos"
    video_dir.mkdir(parents=True, exist_ok=True)
    existing = list(video_dir.glob(f"{video.video_id}.*"))
    if existing:
        return existing[0]
    fmt = os.getenv("YTDLP_FORMAT", "bv*[height<=360]/best[height<=360]/worst")
    ydl_opts = {
        "format": fmt,
        "outtmpl": str(video_dir / f"{video.video_id}.%(ext)s"),
        "quiet": False,
        "noprogress": False,
        "ignoreerrors": False,
        "retries": 3,
    }
    log(f"[download] {video.part} {video.video_id} {video.title}")
    with YoutubeDL(ydl_opts) as ydl:
        ydl.download([video.url])
    files = list(video_dir.glob(f"{video.video_id}.*"))
    if not files:
        raise RuntimeError(f"Video download failed: {video.video_id}")
    return files[0]


def extract_frames(video: EpisodeVideo, video_path: Path) -> List[Path]:
    frames_dir = TMP / "frames" / video.video_id
    if frames_dir.exists():
        shutil.rmtree(frames_dir)
    frames_dir.mkdir(parents=True, exist_ok=True)
    every = int(os.getenv("OCR_EVERY_SECONDS", "15"))
    width = int(os.getenv("OCR_FRAME_WIDTH", "960"))
    max_frames = int(os.getenv("OCR_MAX_FRAMES_PER_VIDEO", "260"))
    out_pattern = str(frames_dir / "frame_%05d.jpg")
    vf = f"fps=1/{every},scale={width}:-1"
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(video_path), "-vf", vf, "-q:v", "4", out_pattern]
    run(cmd)
    frames = sorted(frames_dir.glob("frame_*.jpg"))[:max_frames]
    log(f"[frames] {video.part}: extracted {len(frames)} frames")
    return frames


def avg_hash(img: Image.Image, size: int = 8) -> int:
    small = ImageOps.grayscale(img).resize((size, size))
    pixels = list(small.getdata())
    avg = sum(pixels) / len(pixels)
    bits = 0
    for p in pixels:
        bits = (bits << 1) | (1 if p >= avg else 0)
    return bits


def hamming(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def crop_regions(img: Image.Image) -> List[Tuple[str, Image.Image]]:
    w, h = img.size
    def crop(name: str, box_pct: Tuple[float, float, float, float]) -> Tuple[str, Image.Image]:
        x1, y1, x2, y2 = box_pct
        return name, img.crop((int(w*x1), int(h*y1), int(w*x2), int(h*y2)))
    # Finance program layout: main text panels + stock cards. Keep subtitles off by default to reduce noise.
    include_subtitles = os.getenv("OCR_INCLUDE_SUBTITLES", "false").lower() == "true"
    regions = [
        crop("left_panel", (0.00, 0.08, 0.42, 0.82)),
        crop("center_panel", (0.20, 0.08, 0.82, 0.82)),
        crop("right_panel", (0.55, 0.08, 1.00, 0.86)),
        crop("headline", (0.00, 0.63, 1.00, 0.88)),
    ]
    if include_subtitles:
        regions.append(crop("subtitles", (0.00, 0.78, 1.00, 1.00)))
    return regions


def preprocess_for_ocr(img: Image.Image) -> Image.Image:
    img = img.convert("RGB")
    # Upscale helps Chinese OCR when source is 360p/480p.
    img = img.resize((img.width * 2, img.height * 2))
    gray = ImageOps.grayscale(img)
    gray = ImageOps.autocontrast(gray)
    gray = gray.filter(ImageFilter.SHARPEN)
    return gray


def normalize_text_for_dedupe(text: str) -> str:
    text = re.sub(r"\s+", "", text)
    text = re.sub(r"[\W_]+", "", text, flags=re.UNICODE)
    return text


def ocr_video(video: EpisodeVideo, frames: List[Path]) -> str:
    lang = os.getenv("TESSERACT_LANG", "chi_tra+eng")
    config = os.getenv("TESSERACT_CONFIG", "--psm 6")
    keyframe_threshold = int(os.getenv("KEYFRAME_HASH_DISTANCE", "4"))
    seen_hashes: List[int] = []
    seen_texts: set[str] = set()
    lines: List[str] = []
    for idx, frame in enumerate(frames, start=1):
        try:
            img = Image.open(frame)
            ah = avg_hash(img)
            if any(hamming(ah, old) <= keyframe_threshold for old in seen_hashes[-8:]):
                continue
            seen_hashes.append(ah)
            if idx % 20 == 0 or idx == 1:
                log(f"[ocr] {video.part}: frame {idx}/{len(frames)}")
            for region_name, crop_img in crop_regions(img):
                prep = preprocess_for_ocr(crop_img)
                text = pytesseract.image_to_string(prep, lang=lang, config=config)
                text = text.strip()
                if not text:
                    continue
                norm = normalize_text_for_dedupe(text)
                if len(norm) < 4 or norm in seen_texts:
                    continue
                seen_texts.add(norm)
                lines.append(f"[{video.part}][{frame.name}][{region_name}]\n{text}")
        except Exception as e:
            log(f"[ocr] failed {frame}: {e}")
    result = "\n\n".join(lines)
    out = TRANSCRIPTS / f"{video.date}_{video.part}_{video.video_id}.txt"
    out.write_text(result, encoding="utf-8")
    log(f"[ocr] {video.part}: {len(result)} chars -> {out}")
    return result


def clean_for_matching(text: str) -> str:
    # OCR often adds spaces/newlines between Chinese characters; remove whitespace for matching.
    return re.sub(r"\s+", "", text)


def extract_stocks(text: str, stocks: List[Stock]) -> List[dict]:
    clean = clean_for_matching(text)
    results = []
    for s in stocks:
        count = 0
        matched_aliases = []
        for alias in dict.fromkeys([s.name] + s.aliases + [s.code]):
            alias = alias.strip()
            if not alias or alias in COMMON_FALSE_POSITIVES:
                continue
            # Avoid extremely short ambiguous aliases.
            if not re.fullmatch(r"\d{4}", alias) and len(alias) < 2:
                continue
            c = clean.count(alias)
            if c:
                count += c
                matched_aliases.append(alias)
        if count:
            results.append({
                "code": s.code,
                "name": s.name,
                "industry": s.industry,
                "count": count,
                "aliases": matched_aliases[:8],
            })
    return sorted(results, key=lambda x: (-x["count"], x["code"]))


def extract_themes(text: str) -> List[dict]:
    clean = clean_for_matching(text)
    items = []
    for kw in THEME_KEYWORDS:
        c = clean.count(kw)
        if c:
            items.append({"theme": kw, "count": c})
    return sorted(items, key=lambda x: (-x["count"], x["theme"]))


def evidence_snippets(text: str, terms: Iterable[str], limit: int = 8) -> List[str]:
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines() if line.strip()]
    snippets = []
    for line in lines:
        for term in terms:
            if term and term in line:
                snippets.append(line[:220])
                break
        if len(snippets) >= limit:
            break
    return snippets


def build_report(date: str, videos: List[EpisodeVideo], per_video: Dict[str, dict]) -> None:
    all_stocks_counter = Counter()
    stock_meta = {}
    all_themes_counter = Counter()
    for v in videos:
        r = per_video.get(v.video_id, {})
        for s in r.get("stocks", []):
            key = f"{s['code']} {s['name']}"
            all_stocks_counter[key] += s["count"]
            stock_meta[key] = s
        for t in r.get("themes", []):
            all_themes_counter[t["theme"]] += t["count"]

    report_path = REPORTS / f"{date}.html"
    json_path = REPORTS / f"{date}.json"
    data = {
        "date": date,
        "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(),
        "videos": [v.__dict__ for v in videos],
        "summary_stocks": [{"stock": k, "count": c, **stock_meta.get(k, {})} for k, c in all_stocks_counter.most_common(80)],
        "summary_themes": [{"theme": k, "count": c} for k, c in all_themes_counter.most_common(50)],
        "per_video": per_video,
    }
    json_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def esc(x): return html.escape(str(x))
    stocks_rows = "".join(
        f"<tr><td>{esc(item['code'])}</td><td>{esc(item['name'])}</td><td>{esc(item.get('industry',''))}</td><td>{item['count']}</td><td>{esc(', '.join(item.get('aliases', [])[:5]))}</td></tr>"
        for item in data["summary_stocks"]
    ) or "<tr><td colspan='5'>未辨識到個股；可能是 OCR 沒抓到字卡，或影片下載/OCR 失敗。</td></tr>"
    theme_rows = "".join(f"<tr><td>{esc(t['theme'])}</td><td>{t['count']}</td></tr>" for t in data["summary_themes"]) or "<tr><td colspan='2'>未辨識到題材。</td></tr>"

    video_sections = []
    for v in videos:
        r = per_video.get(v.video_id, {})
        snippets = "".join(f"<li>{esc(s)}</li>" for s in r.get("snippets", [])[:10]) or "<li>無證據片段。</li>"
        video_sections.append(f"""
        <section class='episode'>
          <h3>{esc(v.part)}｜<a href='{esc(v.url)}'>{esc(v.title)}</a></h3>
          <p class='muted'>狀態：{esc(r.get('status','unknown'))}；OCR 字數：{esc(r.get('ocr_chars',0))}；辨識個股：{esc(len(r.get('stocks', [])))}；辨識題材：{esc(len(r.get('themes', [])))}</p>
          <h4>重點證據片段</h4><ul>{snippets}</ul>
        </section>
        """)

    html_doc = f"""<!doctype html>
<html lang='zh-Hant'>
<head>
<meta charset='utf-8'><meta name='viewport' content='width=device-width, initial-scale=1'>
<title>錢線百分百 {esc(date)} 自動整理</title>
<style>
body{{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','Noto Sans TC',Arial,sans-serif;margin:0;background:#f6f7fb;color:#111827;line-height:1.65}}
main{{max-width:1100px;margin:32px auto;background:#fff;border-radius:18px;padding:28px;box-shadow:0 8px 30px rgba(0,0,0,.08)}}
h1{{margin-bottom:4px}}.muted{{color:#6b7280}}table{{border-collapse:collapse;width:100%;margin:12px 0 28px}}td,th{{border-bottom:1px solid #e5e7eb;padding:8px;text-align:left;vertical-align:top}}th{{background:#f3f4f6}}a{{color:#2563eb}}.pill{{display:inline-block;background:#eef2ff;color:#3730a3;border-radius:999px;padding:2px 10px;font-size:13px}}.episode{{border-top:1px solid #e5e7eb;padding-top:18px;margin-top:20px}}
</style>
</head>
<body><main>
<span class='pill'>Cloud OCR Report</span>
<h1>錢線百分百 {esc(date)} 自動整理</h1>
<p class='muted'>產生時間：{esc(data['generated_at'])}｜資料來源：YouTube 畫面 OCR。這是自動整理，不構成投資建議。</p>
<h2>提到個股</h2>
<table><thead><tr><th>代號</th><th>名稱</th><th>產業/題材</th><th>出現次數</th><th>命中字詞</th></tr></thead><tbody>{stocks_rows}</tbody></table>
<h2>產業 / 題材</h2>
<table><thead><tr><th>題材</th><th>出現次數</th></tr></thead><tbody>{theme_rows}</tbody></table>
<h2>各集證據片段</h2>
{''.join(video_sections)}
<p><a href='./index.html'>回報告列表</a>｜<a href='./{esc(date)}.json'>下載 JSON</a></p>
</main></body></html>"""
    report_path.write_text(html_doc, encoding="utf-8")

    # Rebuild report index and homepage.
    report_files = sorted(REPORTS.glob("20*.html"), reverse=True)
    lis = "".join(f"<li><a href='./{p.name}'>{p.stem}</a></li>" for p in report_files)
    index_doc = f"""<!doctype html><html lang='zh-Hant'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width, initial-scale=1'><title>錢線百分百報告列表</title><style>body{{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','Noto Sans TC',Arial,sans-serif;margin:40px;line-height:1.7}}a{{color:#2563eb}}</style></head><body><h1>錢線百分百報告列表</h1><ul>{lis}</ul><p><a href='../index.html'>回首頁</a></p></body></html>"""
    (REPORTS / "index.html").write_text(index_doc, encoding="utf-8")
    (PUBLIC / "index.html").write_text(index_doc.replace("./", "./reports/"), encoding="utf-8")
    log(f"[report] wrote {report_path}")


def main() -> int:
    ensure_dirs()
    log("=== MONEY100 V13 CLOUD PIPELINE ===")
    stocks = build_stock_dictionary()
    channel_url = os.getenv("MONEY100_CHANNEL_URL", "https://www.youtube.com/@ustvmoney100/videos")
    videos = select_target_videos(get_videos_from_channel(channel_url))
    if not videos:
        raise RuntimeError("No matching Money100 videos found. Try running again later or set MONEY100_TARGET_DATE manually.")
    date = videos[0].date
    log(f"[videos] selected {len(videos)} videos for {date}: " + ", ".join(v.part for v in videos))
    per_video: Dict[str, dict] = {}
    for i, video in enumerate(videos, start=1):
        log("=" * 72)
        log(f"[video {i}/{len(videos)}] {video.date} {video.part} {video.video_id}")
        try:
            video_path = download_video(video)
            frames = extract_frames(video, video_path)
            ocr_text = ocr_video(video, frames)
            stocks_found = extract_stocks(ocr_text, stocks)
            themes = extract_themes(ocr_text)
            terms = []
            for s in stocks_found[:20]:
                terms.extend([s["name"], s["code"]] + s.get("aliases", []))
            terms.extend([t["theme"] for t in themes[:20]])
            snippets = evidence_snippets(ocr_text, terms)
            per_video[video.video_id] = {
                "status": "ok",
                "ocr_chars": len(ocr_text),
                "stocks": stocks_found,
                "themes": themes,
                "snippets": snippets,
            }
        except Exception as e:
            log(f"[error] {video.video_id}: {e}")
            per_video[video.video_id] = {"status": "failed", "error": str(e), "ocr_chars": 0, "stocks": [], "themes": [], "snippets": []}
    build_report(date, videos, per_video)
    log("=== DONE ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
