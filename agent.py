import csv, os, time, requests
from datetime import datetime, timedelta, timezone

IG_ID = os.environ["IG_USER_ID"]
TOKEN = os.environ["IG_ACCESS_TOKEN"]
MEDIA_BASE = os.environ["MEDIA_BASE_URL"].rstrip("/")
GEMINI_KEY = os.environ.get("GEMINI_API_KEY")
API = "https://graph.facebook.com/v26.0"
IST = timezone(timedelta(hours=5, minutes=30))
TEST_HOURS = [9, 13, 19, 21]   # time slots to try (IST)

def call(method, path, **params):
    params["access_token"] = TOKEN
    r = requests.request(method, f"{API}/{path}", params=params, timeout=60)
    if not r.ok:
        raise RuntimeError(r.text)
    return r.json()

def best_hour():
    """Try each slot 3 times, then use the one with the highest average reach."""
    stats = {h: [] for h in TEST_HOURS}
    for m in call("GET", f"{IG_ID}/media", fields="id,timestamp", limit=50)["data"]:
        posted = datetime.strptime(m["timestamp"], "%Y-%m-%dT%H:%M:%S%z").astimezone(IST)
        slot = min(TEST_HOURS, key=lambda h: abs(h - posted.hour))
        try:
            d = call("GET", f"{m['id']}/insights", metric="reach")["data"]
            stats[slot].append(d[0]["values"][0]["value"])
        except Exception as e:
            print("No insights for", m["id"], e)
    for h in TEST_HOURS:
        if len(stats[h]) < 3:
            return h
    return max(stats, key=lambda h: sum(stats[h]) / len(stats[h]))

def caption_for(topic):
    if not GEMINI_KEY or not topic:
        return topic
    try:
        r = requests.post(
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent",
            headers={"x-goog-api-key": GEMINI_KEY}, timeout=60,
            json={"contents": [{"parts": [{"text":
                f"Write one short Instagram caption with 5 hashtags about: {topic}. Return only the caption."}]}]})
        r.raise_for_status()
        return r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
    except Exception as e:
        print("Caption failed, using topic:", e)
        return topic

def publish(row):
    url = f"{MEDIA_BASE}/{row['file']}"
    is_video = row["file"].lower().endswith((".mp4", ".mov"))
    kind = row["type"].strip().lower()
    if kind == "reel":
        params = {"media_type": "REELS", "video_url": url,
                  "caption": row["caption"] or caption_for(row["topic"])}
    elif kind == "story":
        params = {"media_type": "STORIES", "video_url" if is_video else "image_url": url}
    else:
        raise ValueError("type must be reel or story")
    cid = call("POST", f"{IG_ID}/media", **params)["id"]
    for _ in range(30):
        status = call("GET", cid, fields="status_code")["status_code"]
        if status == "FINISHED":
            break
        if status in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Processing {status}")
        time.sleep(20)
    else:
        raise RuntimeError("Processing timed out")
    call("POST", f"{IG_ID}/media_publish", creation_id=cid)

def main():
    with open("queue.csv", newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        fields, rows = reader.fieldnames, list(reader)
    now, auto = datetime.now(IST), None
    for row in rows:
        if row["status"]:
            continue
        clock = row["time"]
        if not clock:
            if auto is None:
                auto = f"{best_hour():02d}:00"
            clock = auto
        due = datetime.strptime(f"{row['date']} {clock}", "%Y-%m-%d %H:%M").replace(tzinfo=IST)
        if now < due:
            continue
        try:
            publish(row)
            row["status"] = "posted " + now.strftime("%Y-%m-%d %H:%M")
        except Exception as e:
            row["status"] = "failed"
            print(row["file"], e)
        with open("queue.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()
            w.writerows(rows)
        break  # one post per run

if __name__ == "__main__":
    main()