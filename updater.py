#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
updater.py — محدّث الشبكة الطبية لأمانة للتأمين التعاوني
=========================================================
يعمل على جهازك (لا على Vercel): يحمّل ملفَّي الشبكة من amana.sa، يحلّل الجداول،
ويكتب network_data.json الذي تقرؤه الواجهة مباشرة.

لماذا محلياً؟ تحليل الملفين يستغرق قرابة دقيقة (أكثر من 120 صفحة بحجم A3)،
وهذا يتجاوز أي مهلة على الاستضافة المجانية. الواجهة لا تحلّل شيئاً، فتبقى فورية.

الاستخدام:
    python updater.py                       # يكتشف الملفين من amana.sa ويحمّلهما
    python updater.py --pdf full.pdf --pdf sme.pdf   # ملفات محلية
    python updater.py --keep-pdf            # يحتفظ بالملفات المحمّلة
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import unicodedata
from datetime import datetime, timezone
from urllib.parse import urljoin

SITE = "https://amana.sa/"
# الرابطان كما ظهرا في موقع أمانة (ديسمبر 2026). اسم الملف يتغيّر مع كل تحديث،
# لذلك نكتشف الرابط من الصفحة الرئيسية أولاً ونرجع لهذه القيم عند الفشل.
FALLBACK_URLS = {
    "full": "https://amana.sa/assets/documents/Amana-Full-Network-21-05-2026-Existing-Policies.pdf",
    "sme": "https://amana.sa/assets/documents/Amana-SME-Network-Basic-21-05-2026.pdf",
}
DEFAULT_OUT = "network_data.json"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

PROGRAMS = {
    "full": {
        "title": "الشبكة الكاملة — الوثائق القائمة",
        "short": "الوثائق القائمة",
        "hint": "للوثائق السارية قبل 14-04-2026",
    },
    "sme": {
        "title": "شبكة المنشآت الصغيرة والمتوسطة (SME) — البرنامج الأساسي",
        "short": "SME الأساسي",
        "hint": "للوثائق الجديدة من 14-04-2026",
    },
}

# ---------------------------------------------------------------------------
# التحميل
# ---------------------------------------------------------------------------

def _session(insecure: bool):
    import requests
    # موقع amana.sa لا يرسل الشهادة الوسيطة كاملة. المتصفح يكملها تلقائياً،
    # أما بايثون فيرفض الاتصال (CERTIFICATE_VERIFY_FAILED). مكتبة truststore
    # تجعل بايثون يستخدم مخزن شهادات النظام (Windows/macOS) الذي يكمل السلسلة
    # مثل المتصفح تماماً، دون تعطيل التحقق.
    try:
        import truststore
        truststore.inject_into_ssl()
    except ImportError:
        print("  ! مكتبة truststore غير مثبّتة — شغّل: pip install -r requirements-local.txt")
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Accept": "*/*", "Accept-Language": "ar,en;q=0.8"})
    s.verify = not insecure
    return s


def discover_urls(session) -> dict[str, str]:
    """يقرأ الصفحة الرئيسية ويلتقط رابطي Network List و SME Network Basic."""
    found: dict[str, str] = {}
    try:
        html = _get(session, SITE, 40).text
    except Exception as error:                                   # noqa: BLE001
        print(f"  ! تعذّر فتح {SITE}: {error}")
        return found
    for href in re.findall(r'href\s*=\s*["\']([^"\']+\.pdf)["\']', html, re.I):
        url = urljoin(SITE, href)
        low = url.lower()
        if "network" not in low:
            continue
        if "sme" in low:
            found.setdefault("sme", url)
        elif "full" in low or "existing" in low:
            found.setdefault("full", url)
    return found


def _get(session, url: str, timeout: int):
    """طلب عادي؛ وإن فشل التحقق من الشهادة فقط، نعيد المحاولة دون تحقق مع تنبيه.
    المحتوى ملف PDF عام نتحقق من توقيعه بعد التحميل، ولا نرسل أي بيانات."""
    import requests
    try:
        return session.get(url, timeout=timeout, verify=session.verify)
    except requests.exceptions.SSLError:
        if session.verify is False:
            raise
        import urllib3
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        print("  ! شهادة الموقع غير مكتملة على هذا الجهاز — المتابعة دون التحقق منها")
        session.verify = False
        return session.get(url, timeout=timeout, verify=False)


def download(url: str, dest: str, session, retries: int = 3) -> str:
    for attempt in range(1, retries + 1):
        try:
            print(f"  · تحميل ({attempt}/{retries}): {url}")
            r = _get(session, url, 180)
            r.raise_for_status()
            if not r.content.startswith(b"%PDF"):
                raise RuntimeError(f"المحتوى ليس PDF ({r.headers.get('Content-Type')})")
            with open(dest, "wb") as fh:
                fh.write(r.content)
            print(f"  ✓ {dest} ({len(r.content) / 1_048_576:.1f} ميجابايت)")
            return dest
        except Exception as error:                               # noqa: BLE001
            print(f"  ! {error}")
            time.sleep(2 * attempt)
    raise RuntimeError(f"فشل تحميل {url}")


# ---------------------------------------------------------------------------
# إعادة بناء النص العربي من مواقع الحروف
# ---------------------------------------------------------------------------
# الملفان مصدَّران من Excel بخط Calibri، والعربية مخزّنة بالترتيب البصري.
# إضافة لذلك، بعض الحروف المتصلة (مثل «بي» و«ير») تُرسم كحرف بعرض صفري
# أو مزاح عمودياً فوق الحرف الذي قبله. الحل: نرتّب الحروف من اليمين لليسار،
# ونُلحق كل حرف «طافٍ» بعد الحرف المرسوم تحته.

_MIRROR = str.maketrans("()[]", ")(][")
_LTR = re.compile(r"[0-9A-Za-z@][0-9A-Za-z.\-/:@_]*[0-9A-Za-z]|[0-9A-Za-z]")


def _line_text(line: list[dict]) -> str:
    def zero(c):
        return (c["x1"] - c["x0"]) <= 0.05 * c["size"]
    tops = sorted(c["top"] for c in line if c["text"].strip() and not zero(c))
    base = tops[len(tops) // 2] if tops else line[0]["top"]
    normal, floating = [], []
    for c in line:
        odd = zero(c) or abs(c["top"] - base) > 0.03 * c["size"]
        if odd and c["text"] == " ":
            continue
        (floating if odd and c["text"].strip() else normal).append(c)
    normal.sort(key=lambda c: -(c["x0"] + c["x1"]))
    slots: list[list[str]] = [[c["text"]] for c in normal]
    tail: list[str] = []
    for f in sorted(floating, key=lambda c: c["x0"]):
        host = next((i for i, c in enumerate(normal)
                     if c["text"].strip() and c["x0"] - .01 <= f["x0"] <= c["x1"] + .01), None)
        if host is None and normal:
            host = min(range(len(normal)),
                       key=lambda i: abs((normal[i]["x0"] + normal[i]["x1"]) / 2 - f["x0"]))
        (slots[host] if host is not None else tail).append(f["text"])
    text = "".join("".join(s) for s in slots) + "".join(tail)
    return _LTR.sub(lambda m: m.group(0)[::-1], text).translate(_MIRROR)


def arabic_from_chars(chars: list[dict]) -> str:
    chars = sorted((c for c in chars if c["text"]), key=lambda c: c["top"])
    if not chars:
        return ""
    lines, cur = [], [chars[0]]
    for c in chars[1:]:
        ref = sorted(x["top"] for x in cur)[len(cur) // 2]
        if abs(c["top"] - ref) > c["size"] * 0.8:
            lines.append(cur)
            cur = [c]
        else:
            cur.append(c)
    lines.append(cur)
    text = unicodedata.normalize("NFKC", " ".join(_line_text(l) for l in lines))
    text = re.sub(r"\s+", " ", text).strip(" -")
    # قوس مقلوب عبر سطرين: «سابقاً) … (» ← «(سابقاً … )»
    if text.count("(") == 1 and text.count(")") == 1 and text.index(")") < text.index("("):
        text = text.replace(")", "\0").replace("(", ")").replace("\0", "(")
    text = re.sub(r"\(\s+", "(", re.sub(r"\s+\)", ")", text))
    return "" if text in {"-", "—"} else text


# ---------------------------------------------------------------------------
# التطبيع
# ---------------------------------------------------------------------------

def clean(value) -> str:
    if value is None:
        return ""
    text = re.sub(r"\s+", " ", str(value).replace("\n", " ")).strip()
    return "" if text in {"-", "—", "–"} else text


def normalize_phone(raw: str) -> str | None:
    """رقم سعودي واحد ← صيغة محلية. لا يخترع أرقاماً: الطول الخاطئ يُرفض."""
    d = re.sub(r"\D", "", raw.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")))
    if d.startswith("00966"):
        d = d[5:]
    elif d.startswith("966") and len(d) >= 12:
        d = d[3:]
    if len(d) == 9 and d[0] in "15":          # سقط الصفر الأول: 177225222
        d = "0" + d
    for pattern in (r"920\d{6}", r"800\d{7}", r"01[1-7]\d{7}", r"05\d{8}"):
        if re.fullmatch(pattern, d):
            return d
    return None


def extract_phones(text: str) -> list[str]:
    found: list[str] = []
    for chunk in re.split(r"[/,،;|]|\s{2,}|\bor\b|و", text or ""):
        number = normalize_phone(chunk)
        if number and number not in found:
            found.append(number)
    return found


KIND_AR = {
    "clinic": "مجمع / مركز طبي",
    "hospital": "مستشفى",
    "optical": "بصريات",
    "dental": "أسنان",
    "physiotherapist": "علاج طبيعي وتأهيل",
    "rehabilitation&physiotherapist": "علاج طبيعي وتأهيل",
    "diagnostic center": "مركز تشخيص",
    "pharmacy": "صيدلية",
    "psychiatry": "طب نفسي",
    "tele con & home care": "استشارات عن بُعد ورعاية منزلية",
    "lab": "مختبر",
    "laboratory": "مختبر",
}


def kind_ar(raw: str) -> str:
    key = re.sub(r"\s+", " ", raw.replace("Phy siotherapist", "Physiotherapist")).strip().lower()
    return KIND_AR.get(key, raw.title() if raw else "أخرى")


def moh_note(raw: str) -> str:
    low = raw.lower()
    if not low:
        return ""
    if "gms" in low:
        return "حسب تصنيف GMS الحالي"
    if "direct" in low or "circular" in low or "crcl" in low:
        return "دخول مباشر لكل الفئات (تعميم 11)"
    return raw


def network_label(header: str) -> str:
    text = re.sub(r"\bnetwork\b", "", header, flags=re.I)
    text = re.sub(r"\s*-\s*", " - ", text)
    return re.sub(r"\s+", " ", text).strip(" -")


def coords(x: str, y: str):
    try:
        a, b = float(x), float(y)
    except (TypeError, ValueError):
        return None
    if 15 <= b <= 33 and 34 <= a <= 56:       # معكوسة
        a, b = b, a
    if 15 <= a <= 33 and 34 <= b <= 56:
        return [round(a, 6), round(b, 6)]
    return None


def iso_date(raw: str) -> str:
    m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", raw)
    return f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}" if m else ""



# ---------------------------------------------------------------------------
# تصحيح عيوب الخط في الملفين
# ---------------------------------------------------------------------------
# خط Calibri في الملفين يسجّل بعض الحروف المتصلة بحرف خاطئ (يُسقط الراء أو
# النقاط). هذا عيب في الـ PDF نفسه لا يُستعاد من المواقع، فنصحّح الكلمات
# الشائعة، والواجهة تبحث بهيكل الحروف (بلا نقاط) فلا يضيع أي اسم.

WORD_FIXES = {
    "سركة": "شركة", "سركه": "شركه", "شكة": "شركة", "شكه": "شركه",
    "بضيات": "بصريات", "للبضيات": "للبصريات", "البضيات": "البصريات",
    "الخي": "الخبر", "بالخي": "بالخبر", "مغرني": "مغربي", "المغرني": "المغربي",
    "الغرني": "الغربي", "الشقية": "الشرقية", "الشق": "الشرق",
    "الشفي": "الشرقي", "الجنوني": "الجنوبي", "الوطبيى": "الوطني", "ببيى": "بني",
    "اليىىهة": "النزهة", "اليىىهه": "النزهه", "الخفحي": "الخفجي", "خيي": "خيبر",
    "الخياء": "الخبراء", "الفاراني": "الفارابي", "الرواني": "الروابي", "الميز": "المبرز",
    "طيجل": "طبرجل", "صرىماء": "ضرما", "مشفة": "مشرفة", "الاخضى": "الأخضر",
    "الاخصرى": "الأخضر", "الاميىر": "الأمير", "التميىر": "التميز", "المتميىر": "المتميز",
    "المتميىرة": "المتميزة", "المميىر": "المميز", "عنيىرة": "عنيزة", "بعنيىرة": "بعنيزة",
    "حسيىر": "حسين", "حسيرى": "حسين", "عيىر": "عين", "العيىر": "العين", "سرورة": "شرورة", "اليكات": "بركات", "شق": "شرق",
}

CITY_AR = {   # تُكتب يدوياً للمدن التي أفسدها الخط أو اختلف رسمها بين الصفوف
    "Abu Rakah": "أبو راكة", "Al Birk": "البرك", "Al Dawadmi": "الدوادمي",
    "Al Edabi": "العيدابي", "Al Mobrez": "المبرز", "Bani Malek": "بني مالك",
    "Darma": "ضرما", "Hawtat Bani Tamim": "حوطة بني تميم", "Howtat Bni Sudayer": "حوطة سدير",
    "Khafji": "الخفجي", "Khaybar": "خيبر", "Khibar Al Janoub": "خيبر الجنوب",
    "Khobar": "الخبر", "Nafi": "نفي", "Riyadh Al Khobaraa": "رياض الخبراء",
    "Sarat Obeida": "سراة عبيدة", "Sharoora": "شرورة", "Tabarjal": "طبرجل",
    "Unayzah": "عنيزة", "Wadi Al Dawaser": "وادي الدواسر", "Zulfi": "الزلفي",
    "Al Khorma": "الخرمة", "Bish": "بيش", "Jizan": "جازان", "Al Beda": "البدع",
    "Dawamt Al Jandal": "دومة الجندل", "Qurayat Al Olaya": "قرية العليا",
    "Hait": "الحائط", "Al Haet": "الحائط", "Rafiah": "الرفيعة", "Al Rafeaa": "الرفيعة",
    "Al Dahran": "الظهران", "Ihsaa": "الأحساء",
}

REGION_AR = {
    "Riyadh": "الرياض", "Makkah": "مكة المكرمة", "Madina": "المدينة المنورة",
    "Eastern Region": "المنطقة الشرقية", "Qassim": "القصيم", "Assir": "عسير",
    "Tabuk": "تبوك", "Hail": "حائل", "Northern Border": "الحدود الشمالية",
    "Jizan": "جازان", "Najran": "نجران", "Al Baha": "الباحة", "Al Jouf": "الجوف",
}


def fix_words(text: str) -> str:
    def one(word: str) -> str:
        if word in WORD_FIXES:
            return WORD_FIXES[word]
        word = re.sub(r"يىر$", "ين", word)        # الياسميىر ← الياسمين
        word = re.sub(r"(?<=\S\S)يى$", "ي", word)  # الثانيى ← الثاني
        word = re.sub(r"ىي$", "ي", word)            # الدوادمىي ← الدوادمي
        return word
    return re.sub(r"[؀-ۿ]+", lambda m: one(m.group(0)), text)


def canonical_places(programs: list[dict]) -> None:
    """يوحّد اسم المدينة العربي لكل مدينة إنجليزية (بالأغلبية + القاموس)."""
    from collections import Counter, defaultdict
    votes: dict[str, Counter] = defaultdict(Counter)
    for program in programs:
        for row in program["rows"]:
            votes[row["city"].strip().title()][fix_words(row["city_ar"])] += 1
    city_map = {en: CITY_AR.get(en) or (c.most_common(1)[0][0] or en) for en, c in votes.items()}
    for program in programs:
        for row in program["rows"]:
            en = row["city"].strip().title()
            row["city_ar"] = city_map.get(en, en)
            row["region_ar"] = REGION_AR.get(row["region"], fix_words(row["region_ar"]) or row["region"])
            row["name_ar"] = fix_words(row["name_ar"])
            row["district_ar"] = fix_words(row["district_ar"])

# ---------------------------------------------------------------------------
# تحليل ملف واحد
# ---------------------------------------------------------------------------

def _col(headers: list[str], *needles: str) -> int | None:
    for i, h in enumerate(headers):
        low = h.lower()
        if any(n in low for n in needles):
            return i
    return None


def parse_pdf(path: str, program: str) -> dict:
    import pdfplumber

    rows_out: list[dict] = []
    networks: list[str] = []
    meta_text = ""
    started = time.time()
    with pdfplumber.open(path) as pdf:
        total = len(pdf.pages)
        meta_text = pdf.pages[0].extract_text(layout=False)[:600] if total else ""
        for number, page in enumerate(pdf.pages, start=1):
            for table in page.find_tables():
                data = table.extract()
                if not data:
                    continue
                headers = [clean(h) for h in data[0]]
                if not headers or headers[0].lower() != "region":
                    continue
                idx = {
                    "region": 0,
                    "city": _col(headers, "city"),
                    "type": _col(headers, "type"),
                    "code": _col(headers, "npcode"),
                    "name": _col(headers, "provider name"),
                    "owner": _col(headers, "owner", "onwer"),
                    "cls": _col(headers, "classification (mpn", "cchi classification"),
                    "gx": _col(headers, "google x"),
                    "gy": _col(headers, "google y"),
                    "moh_s": _col(headers, "for saudi"),
                    "moh_n": _col(headers, "non-saudi", "non- saudi"),
                    "exp": _col(headers, "expiry"),
                    "phone": _col(headers, "phone"),
                    "district": _col(headers, "district"),
                }
                net_cols = [i for i, h in enumerate(headers) if "network" in h.lower()]
                if not networks:
                    networks = [network_label(headers[i]) for i in net_cols]
                d = idx["district"]
                ar_cols = {"district_ar": d + 1, "city_ar": d + 2, "region_ar": d + 3,
                           "name_ar": d + 4}

                ar_left = min(c[0] for c in table.rows[0].cells[d + 1:] if c)
                page_chars = [c for c in page.chars if c["x1"] >= ar_left - 1]

                for r_index, row in enumerate(data[1:], start=1):
                    get = lambda k: clean(row[idx[k]]) if idx.get(k) is not None and idx[k] < len(row) else ""  # noqa: E731
                    name = get("name")
                    code = get("code")
                    if not name and not code:
                        continue
                    cells = table.rows[r_index].cells
                    arabic = {}
                    for field, ci in ar_cols.items():
                        box = cells[ci] if ci < len(cells) else None
                        if not box:
                            arabic[field] = ""
                            continue
                        x0, top, x1, bottom = box
                        inside = [c for c in page_chars
                                  if x0 <= (c["x0"] + c["x1"]) / 2 <= x1
                                  and top <= (c["top"] + c["bottom"]) / 2 <= bottom]
                        arabic[field] = arabic_from_chars(inside)

                    nets = []
                    for i in net_cols:
                        v = clean(row[i]) if i < len(row) else ""
                        if v in {"√", "✓", "✔"}:
                            nets.append(1)
                        elif not v:
                            nets.append(0)
                        else:
                            nets.append("طوارئ وإحالة" if "emergency" in v.lower() else v)

                    rows_out.append({
                        "code": code,
                        "name": name,
                        "name_ar": arabic["name_ar"],
                        "type": get("type"),
                        "kind": kind_ar(get("type")),
                        "owner": "حكومي (وزارة الصحة)" if get("owner").upper() == "MOH" else ("خاص" if get("owner") else ""),
                        "cls": get("cls"),
                        "region": get("region"),
                        "region_ar": arabic["region_ar"],
                        "city": get("city"),
                        "city_ar": arabic["city_ar"],
                        "district": get("district"),
                        "district_ar": arabic["district_ar"],
                        "phones": extract_phones(get("phone")),
                        "geo": coords(get("gx"), get("gy")),
                        "expiry": iso_date(get("exp")),
                        "moh_s": moh_note(get("moh_s")),
                        "moh_n": moh_note(get("moh_n")),
                        "n": nets,
                    })
            if number % 10 == 0 or number == total:
                print(f"    … {number}/{total} صفحة — {len(rows_out)} منشأة")

    update = re.search(r"NW Update\s*:\s*([\d\-/]+)", meta_text)
    print(f"  ✓ {len(rows_out)} منشأة في {time.time() - started:.0f} ثانية")
    return {
        "id": program,
        **PROGRAMS[program],
        "nw_update": update.group(1) if update else "",
        "networks": networks,
        "rows": rows_out,
    }


def guess_program(path: str) -> str:
    return "sme" if "sme" in os.path.basename(path).lower() else "full"


# ---------------------------------------------------------------------------
# نقطة الدخول
# ---------------------------------------------------------------------------

def main() -> int:
    for stream in (sys.stdout, sys.stderr):          # نافذة CMD في ويندوز لا تكتب العربية افتراضياً
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:                                        # noqa: BLE001
            pass
    ap = argparse.ArgumentParser(description="توليد network_data.json من ملفات شبكة أمانة")
    ap.add_argument("--pdf", action="append", default=[],
                    help="ملف PDF محلي (يمكن تكرارها). يُستنتج البرنامج من الاسم (SME أو Full)")
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--keep-pdf", action="store_true", help="الاحتفاظ بالملفات المحمّلة")
    ap.add_argument("--insecure", action="store_true", help="تعطيل التحقق من شهادة SSL (للطوارئ فقط)")
    args = ap.parse_args()

    print("\n=== محدّث الشبكة الطبية — أمانة ===\n")
    jobs: list[tuple[str, str, str]] = []          # (program, path, source)
    downloaded: list[str] = []
    if args.pdf:
        for path in args.pdf:
            if not os.path.exists(path):
                print(f"  ✗ غير موجود: {path}")
                return 2
            jobs.append((guess_program(path), path, os.path.basename(path)))
    else:
        session = _session(args.insecure)
        urls = {**FALLBACK_URLS, **discover_urls(session)}
        for program, url in urls.items():
            dest = f"amana_{program}.pdf"
            try:
                download(url, dest, session)
            except RuntimeError as error:
                print(f"  ✗ {error}")
                if not os.path.exists(dest):
                    return 2
                print(f"  · استخدام النسخة السابقة: {dest}")
            downloaded.append(dest)
            jobs.append((program, dest, url))

    programs = []
    for program, path, source in sorted(jobs, key=lambda j: j[0]):
        print(f"\n[{PROGRAMS[program]['short']}] {path}")
        parsed = parse_pdf(path, program)
        parsed["source"] = source
        programs.append(parsed)

    canonical_places(programs)
    payload = {
        "meta": {
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "generator": "updater.py",
            "sample": False,
        },
        "programs": programs,
    }
    # إن لم تتغير الشبكة نترك الملفات كما هي، فلا يُنشأ commit ولا نشر بلا داعٍ
    # (مهم للتحديث التلقائي عبر GitHub Actions).
    try:
        with open(args.out, encoding="utf-8") as fh:
            if json.load(fh).get("programs") == json.loads(json.dumps(programs, ensure_ascii=False)):
                print(f"\n= لا تغيير في الشبكة منذ آخر تحديث — {args.out} لم يُعدَّل.")
                for path in downloaded:
                    if not args.keep_pdf:
                        os.remove(path)
                return 0
    except (OSError, ValueError):
        pass
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))
    # نسخة JS من البيانات: تجعل index.html يعمل حتى عند فتحه مباشرة من المجلد
    # (المتصفح يمنع fetch من file:// لكنه يسمح بوسم <script>).
    js_out = os.path.splitext(args.out)[0] + ".js"
    with open(js_out, "w", encoding="utf-8") as fh:
        fh.write("window.NETWORK_DATA=")
        json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))
        fh.write(";\n")

    print(f"\n✓ {args.out} ({os.path.getsize(args.out) / 1024:.0f} كيلوبايت)")
    for p in programs:
        rows = p["rows"]
        n = max(len(rows), 1)
        print(f"  {p['short']}: {len(rows)} منشأة · {len(p['networks'])} شبكة · "
              f"هاتف {sum(1 for r in rows if r['phones']) * 100 // n}% · "
              f"إحداثيات {sum(1 for r in rows if r['geo']) * 100 // n}% · "
              f"اسم عربي {sum(1 for r in rows if r['name_ar']) * 100 // n}%")
    if not args.keep_pdf:
        for path in downloaded:
            os.remove(path)
    print("\nارفع network_data.json مع index.html ثم أعد النشر.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
