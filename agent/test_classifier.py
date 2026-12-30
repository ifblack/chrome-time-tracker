from classifier import classify

CASES = [
    ("https://www.youtube.com/watch?v=1", "Cell Biology Lecture - USABO", "study"),
    ("https://www.youtube.com/watch?v=2", "Genshin Impact Gameplay Walkthrough", "game"),
    ("https://www.khanacademy.org/science/biology", "Biology library", "study"),
    ("https://poki.com/en/g/subway-surfers", "Subway Surfers", "game"),
    ("https://www.bilibili.com/video/BV1", "高中生物课程：细胞呼吸知识点", "study"),
    ("https://www.bilibili.com/video/BV2", "原神游戏实况 开黑", "game"),
    ("https://www.youtube.com/shorts/abc", "funny clip", "video"),
    ("https://game.bilibili.com/detail", "some game", "game"),
    ("https://news.example.com/a", "Today headlines", "other"),
]

if __name__ == "__main__":
    failed = 0
    for url, title, want in CASES:
        got = classify(url, title)
        ok = got["category"] == want
        failed += not ok
        print(("OK " if ok else "FAIL"), want, "->", got, "|", title)
    raise SystemExit(1 if failed else 0)
