"""Ganti teks di PDF yang sudah jadi tanpa membangun ulang.

Pemakaian:
  python3 pdfedit.py in.pdf out.pdf edits.json [fontdir ...]

edits.json: daftar {"old": "...", "new": "...", "lines": [opsional, isi baris eksplisit]}
Teks dicari per halaman (baris digabung dengan spasi). Baris yang tersentuh
plus sisa paragrafnya dihapus (redact) lalu ditulis ulang dengan font yang sama:
rata kiri-kanan untuk baris penuh, rata kiri untuk baris terakhir paragraf,
rata tengah (dengan letter-spacing asal) untuk judul yang ditengahkan.
"""
import fitz, json, re, sys, os, glob, warnings
warnings.filterwarnings("ignore")

FONT_DIRS = ["/tmp/fonts"]


def norm_font(name):
    name = name.split("+", 1)[-1]
    name = re.sub(r"-Identity-H$", "", name)
    return name.replace("-", "").replace("_", "").lower()


def find_fonts(dirs):
    reg = {}
    for d in dirs:
        for p in glob.glob(os.path.join(d, "**", "*.[ot]tf"), recursive=True):
            k = norm_font(os.path.splitext(os.path.basename(p))[0])
            if "/static/" in p or k not in reg:
                reg[k] = p
    return reg


class Line:
    def __init__(self, chars):
        self.chars = sorted(chars, key=lambda c: c["x0"] - (0.05 if c["x1"] - c["x0"] < 0.01 else 0))  # ligatur: huruf kedua lebarnya nol, taruh sebelum huruf berikutnya
        self.y = max(self.chars, key=lambda c: c["size"])["oy"]  # baseline baris (bukan superskrip)
        self.x0 = self.chars[0]["x0"]
        ns = [c for c in self.chars if not c["c"].isspace()]
        self.x1 = max(c["x1"] for c in ns) if ns else self.chars[-1]["x1"]
        self.size = max(c["size"] for c in self.chars)
        self.top = min(c["y0"] for c in self.chars)
        self.bot = max(c["y1"] for c in self.chars)
        # teks + gaya per karakter; sisipkan spasi bila ada celah antar span
        self.text, self.style = "", []
        prev = None
        for c in self.chars:
            if prev is not None and c["x0"] - prev["x1"] > 0.15 * c["size"] and not prev["c"].isspace() and not c["c"].isspace():
                self.text += " "; self.style.append(prev["st"])
            self.text += c["c"]; self.style.append(c["st"])
            prev = c
        # jarak antarkata aktual (untuk membedakan baris rata vs akhir paragraf)
        self.gaps = []
        prev_ns = None; seen_space = False
        for c in self.chars:
            if c["c"].isspace():
                seen_space = True; continue
            if prev_ns is not None and seen_space:
                self.gaps.append(c["x0"] - prev_ns["x1"])
            prev_ns = c; seen_space = False
        # buang spasi di ujung
        while self.text.endswith(" "):
            self.text = self.text[:-1]; self.style.pop()


def page_lines(page):
    raw = page.get_text("rawdict", flags=0)
    chars = []
    for b in raw["blocks"]:
        for l in b.get("lines", []):
            for s in l["spans"]:
                st = (s["font"], round(s["size"], 2), s["color"])
                for ch in s["chars"]:
                    x0, y0, x1, y1 = ch["bbox"]
                    chars.append(dict(c=ch["c"], x0=x0, x1=x1, y0=y0, y1=y1, oy=round(ch["origin"][1], 1), size=s["size"], st=st))
    rows = {}
    for c in chars:
        key = None
        for k in rows:
            if abs(k - c["oy"]) < 0.6:
                key = k; break
        rows.setdefault(key if key is not None else c["oy"], []).append(c)
    # superskrip (mis. nomor rujukan "[17]") ikut baris di bawahnya, dengan `rise` di gaya hurufnya,
    # supaya ikut tersusun ulang dan tidak terhapus saat baris diedit
    keys = sorted(rows)
    for k in keys:
        small = rows[k]
        sz = max(c["size"] for c in small)
        for k2 in keys:
            if k2 is k or k2 not in rows or not (0 < k2 - k <= 0.6 * 14): continue
            big = rows[k2]
            bsz = max(c["size"] for c in big)
            if sz < 0.8 * bsz and 0 < k2 - k <= 0.6 * bsz and \
               min(c["x0"] for c in small) >= min(c["x0"] for c in big) - 1 and max(c["x1"] for c in small) <= max(c["x1"] for c in big) + 30:
                for c in small:
                    c["st"] = c["st"] + (round(k2 - c["oy"], 2),)
                big.extend(small)
                del rows[k]
                break
    lines = [Line(v) for k, v in sorted(rows.items())]
    lines = [l for l in lines if l.text.strip() and not l.text.strip().isdigit()]
    for l in lines:
        l.page = page
    return lines


class Doc:
    def __init__(self, path, fontdirs):
        self.doc = fitz.open(path)
        self.fontreg = find_fonts(fontdirs)
        self.fonts = {}
        # tepi kanan teks = modus x1 baris-baris panjang
        xs = []
        for p in self.doc:
            for l in page_lines(p):
                if l.x1 - l.x0 > 0.6 * p.rect.width:
                    xs.append(round(l.x1))
        self.right = max(set(xs), key=xs.count) if xs else None
        self.log = []
        # faktor lebar: font asli (dengan kerning/versi) vs font kita, per gaya
        acc = {}
        for p in list(self.doc)[:40]:
            raw = p.get_text("rawdict", flags=0)
            for b in raw["blocks"]:
                for l in b.get("lines", []):
                    for sp in l["spans"]:
                        st = (sp["font"], round(sp["size"], 2), sp["color"])
                        try:
                            f = self.font(st[0])[0]
                        except SystemExit:
                            continue
                        for ch in sp["chars"]:
                            if ch["c"].isspace():
                                continue
                            a = acc.setdefault(norm_font(st[0]), [0.0, 0.0])
                            a[0] += ch["bbox"][2] - ch["bbox"][0]
                            a[1] += f.text_length(ch["c"], sp["size"])
        self.k = {k: (v[0] / v[1] if v[1] else 1.0) for k, v in acc.items()}

    def font(self, fname):
        k = norm_font(fname)
        if k not in self.fonts:
            p = self.fontreg.get(k)
            if not p:
                raise SystemExit(f"Font tidak ditemukan: {fname} ({k})")
            self.fonts[k] = (fitz.Font(fontfile=p), p, "F" + str(len(self.fonts)))
        return self.fonts[k]

    def width(self, text, style):
        w = 0
        for t, st in runs(text, style):
            w += self.font(st[0])[0].text_length(t, st[1]) * self.k.get(norm_font(st[0]), 1.0)
        return w

    def apply(self, edits):
        done = {i: 0 for i in range(len(edits))}
        for pno in range(self.doc.page_count):
            page = self.doc[pno]
            for i, e in enumerate(edits):
                if "swap" in e:
                    if e.get("page_contains") and e["page_contains"] not in page.get_text():
                        continue
                    done[i] += self.swap(page, e)
                    continue
                if e.get("page_contains") and e["page_contains"] not in page.get_text():
                    continue
                if e.get("page_lacks") and e["page_lacks"] in page.get_text():
                    continue
                while True:
                    lines = page_lines(page)
                    nlines = len(lines)
                    if pno + 1 < self.doc.page_count and lines and lines[-1].x1 >= self.right - 0.6 * lines[-1].size:
                        last = lines[-1]
                        for l in page_lines(self.doc[pno + 1]):
                            if abs(l.x0 - last.x0) > 1 or abs(l.size - last.size) > 0.2 or set(x[0] for x in l.style) - set(x[0] for x in last.style) - set(x[0] for x in lines[0].style):
                                break
                            lines.append(l)
                            if l.x1 < self.right - 0.6 * l.size:
                                break
                    r = self.apply_one(page, lines, e, nlines)
                    if not r:
                        break
                    done[i] += 1
                    self.log.append((pno + 1, e["old"][:60]))
        return done

    def swap(self, page, e):
        """Ganti satu karakter (mis. '—' jadi '|') tanpa menggeser teks lain.
        Seluruh baris dihapus lalu tiap karakter ditulis ulang di posisi aslinya
        (menghapus satu karakter saja membuat sisa baris bergeser ke kiri)."""
        todo = [l for l in page_lines(page) if re.search(e["line_re"], l.text) and e["swap"] in l.text]
        for l in todo:
            sz = l.size
            page.add_redact_annot(fitz.Rect(min(c["x0"] for c in l.chars) - 0.3, l.y - 0.8 * sz,
                                            max(c["x1"] for c in l.chars) + 0.3, l.y + 0.15 * sz))
        if todo:
            page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=fitz.PDF_REDACT_LINE_ART_NONE, text=fitz.PDF_REDACT_TEXT_REMOVE)
        n = 0
        for l in todo:
            # tulis per kata di posisi huruf pertamanya (ligatur fi/fl tetap utuh)
            word, x0, st0 = "", None, None
            for c in l.chars + [dict(c=" ")]:
                if c["c"].isspace() or c["c"] == e["swap"]:
                    if word:
                        # spasi eksplisit supaya teks tetap terpisah saat disalin (kerning bisa merapatkan kata)
                        tail = " " if c["c"].isspace() else ""
                        self.ins(page, x0, l.y, word.replace("\u2060", "") + tail, st0)
                        word = ""
                    if c["c"] == e["swap"]:
                        st = c["st"]
                        w = self.width(e["with"], [st] * len(e["with"]))
                        self.ins(page, (c["x0"] + c["x1"]) / 2 - w / 2, c["oy"], e["with"], st)
                        n += 1
                    continue
                if not word:
                    x0, st0 = c["x0"], c["st"]
                elif c["st"] != st0:
                    self.ins(page, x0, l.y, word.replace("\u2060", ""), st0)
                    word, x0, st0 = "", c["x0"], c["st"]
                word += c["c"]
        return n

    def apply_one(self, page, lines, e, nlines=None):
        old, new = e["old"], e["new"]
        self._left = bool(e.get("left"))
        # gabung baris
        full, owner, sty = "", [], []
        for li, l in enumerate(lines):
            if full:
                sep = "" if (full.endswith("-") and not full.endswith(" -")) or full.endswith("\u00ad") else " "
                full += sep; owner += [li] * len(sep); sty += [l.style[0]] * len(sep)
            full += l.text; owner += [li] * len(l.text); sty += l.style
        pat = re.escape(old).replace("\\ ", " ")
        pat = pat.replace("—", "\\s?—\\s?").replace("–", "\\s?–\\s?").replace(" ", "\\s?")
        # em dash di ujung `old` jangan ikut menelan spasi/baris sesudahnya (atau sebelumnya)
        if old.endswith(("—", "–")): pat = pat[:-3]
        if old.startswith(("—", "–")): pat = pat[3:]
        # tanda pemenggalan lunak (soft hyphen) boleh muncul di antara huruf
        pat = re.sub(r"(\w)(?=\w)", lambda mm: mm.group(1) + "\u00ad?", pat)
        m = re.search(pat, full)
        if not m:
            return False
        k = m.start(); old = m.group(0)
        if nlines is not None and owner[k] >= nlines:
            return False
        a, b = owner[k], owner[k + len(old) - 1]
        right = self.right
        pw = page.rect.width
        left_margin = min(l.x0 for l in lines if l.page is page)

        def centered(l):
            return abs((l.x0 - left_margin) - (right - l.x1)) < 4 and l.x0 - left_margin > 2

        def natural_gap(l):
            st = l.style[0]
            return self.font(st[0])[0].text_length(" ", st[1])

        def is_last(l, nxt):
            if getattr(self, "_left", False):
                # rata kiri: ujung paragraf hanya dari jarak vertikal/indentasi, bukan sisa lebar baris
                if nxt is None or nxt.page is not l.page: return True
                if abs((nxt.y - l.y) - 1.592 * l.size) > 0.8: return True
                if abs(nxt.x0 - l.x0) > 1 or nxt.size != l.size: return True
                return False
            if right - l.x1 > 0.6 * l.size: return True
            if nxt is None:
                if l.gaps:
                    g = sum(l.gaps) / len(l.gaps)
                    return abs(g - natural_gap(l)) < 0.06 * natural_gap(l)
                return False
            if l.gaps and right - l.x1 > 1.5:
                g = sum(l.gaps) / len(l.gaps)
                if abs(g - natural_gap(l)) < 0.06 * natural_gap(l): return True
            if nxt.page is not l.page: return False
            if nxt.y - l.y > 1.35 * (l.size * 1.48): return True
            if abs(nxt.x0 - l.x0) > 1 or nxt.size != l.size: return True
            if ". . ." in nxt.text: return True
            return False

        center = e.get("center") if "center" in e else all(centered(lines[i]) for i in range(a, b + 1))
        # perluas sampai akhir paragraf (kecuali judul / baris eksplisit)
        ends = [b]
        if not center and "lines" not in e:
            bb = b
            while bb + 1 < len(lines) and not is_last(lines[bb], lines[bb + 1]):
                bb += 1; ends.append(bb)
        self._left = bool(e.get("left"))
        self._greedy = bool(e.get("greedy"))
        res = None
        for fill in (0.85, 0.6):
            e["_fill"] = fill
            cands = []
            for b in ends:
                self._last_cost = 0.0
                r = self.try_region(page, lines, a, b, full, owner, sty, k, old, new, e, center, right, is_last)
                if r is not None:
                    cands.append((self._last_cost + 0.5 * (b - a), r))
            if cands:
                res = min(cands, key=lambda c: c[0])[1]
                break
        if res is None:
            raise SystemExit(f"Hal {page.number+1}: teks baru tidak muat: {old[:60]}")
        region, out, last_is_end = res
        self._left = bool(e.get("left"))
        return self.render(page, region, out, last_is_end, center, left_margin, right)

    def try_region(self, page, lines, a, b, full, owner, sty, k, old, new, e, center, right, is_last):
        region = lines[a:b + 1]
        # teks wilayah + gaya
        s0 = owner.index(a)
        s1 = len(owner) - 1 - owner[::-1].index(b)
        rtext = full[s0:s1 + 1]
        rsty = sty[s0:s1 + 1]
        kk = k - s0
        st_new = rsty[kk] if not rtext[kk].isspace() else rsty[min(kk + 1, len(rsty) - 1)]
        ntext = rtext[:kk] + new + rtext[kk + len(old):]
        nsty = rsty[:kk] + map_style(old, rsty[kk:kk + len(old)], new) + rsty[kk + len(old):]
        if "\u00ad" in ntext:  # buang pemenggalan lunak lama; baris disusun ulang tanpa memenggal kata
            # pemenggalan di ujung wilayah tetap dipakai: sisa katanya ada di baris berikut yang tidak disentuh
            keep = [i for i, ch in enumerate(ntext) if ch != "\u00ad" or i == len(ntext) - 1]
            ntext = "".join(ntext[i] for i in keep); nsty = [nsty[i] for i in keep]
        last_is_end = is_last(region[-1], lines[b + 1] if b + 1 < len(lines) else None)
        if e.get("justify_last"):  # baris terakhir wilayah salah terdeteksi sebagai akhir paragraf
            last_is_end = False

        # susun baris baru
        if "lines" in e:
            out, pos = [], 0
            for t in e["lines"]:
                # akhiran \u00ad di baris eksplisit = pemenggalan kata (digambar sebagai tanda hubung)
                tt = t.replace("\u00ad", "")
                j = ntext.find(tt, pos)
                if j < 0: raise SystemExit(f"baris eksplisit tidak cocok: {t}")
                ts = nsty[j:j + len(tt)]
                if t.endswith("\u00ad"): t, ts = tt + "\u00ad", ts + ts[-1:]
                out.append((t, ts)); pos = j + len(tt)
        elif center:
            if len(region) > 1:
                raise SystemExit(f"Hal {page.number+1}: judul tengah lebih dari 1 baris, beri 'lines': {old[:50]}")
            out = [(ntext, nsty)]
        else:
            toks = tokens(ntext, nsty)
            out = self.breaks(toks, region, right, last_is_end)
            if out is None:
                return None
            if not last_is_end:
                if not out[-1] or self.tok_width(out[-1]) < e.get("_fill", 0.85) * (right - region[-1].x0):
                    return None
            out = [toks_to_line(c) for c in out]
        return region, out, last_is_end

    def render(self, page, region, out, last_is_end, center, left_margin, right):
        # hapus baris lama
        pages = []
        lm = min(l.x0 for l in region)
        for l in region:
            # baris yang menjorok karena didahului superskrip (mis. "[17]") jangan ikut menghapus superskripnya
            x0 = l.x0 + 0.4 if l.x0 > lm + 1 else l.x0 - 0.5
            top = min([l.y - 0.55 * l.size] + [c["y0"] + 0.5 for c in l.chars if len(c["st"]) > 3])
            r = fitz.Rect(x0, top, max(l.x1, right) + 3, l.y - 0.1 * l.size)
            l.page.add_redact_annot(r)
            if l.page not in pages: pages.append(l.page)
        for pg in pages:
            pg.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=fitz.PDF_REDACT_LINE_ART_NONE, text=fitz.PDF_REDACT_TEXT_REMOVE)

        # tulis baris baru
        for li, (t, ts) in enumerate(out):
            if li >= len(region) or not t:
                continue
            l = region[li]
            if center:
                # letter-spacing diukur dari baris judul yang tidak selebar halaman
                # (baris selebar halaman di aslinya juga diregangkan antarkata)
                ref = [r for r in region if not (r.x0 <= left_margin + 1 and r.x1 >= right - 1)] or region
                self.draw_center(l.page, ref[-1], t, ts, left_margin, right, y=l.y)
                continue
            final = (li == len(out) - 1 or not out[li + 1][0]) and last_is_end
            if li == len(region) - 1 and not last_is_end:
                final = False
            keep = [i for i, ch in enumerate(t) if ch != "\u2060"]  # word joiner tidak punya glyph
            t = "".join(t[i] for i in keep); ts = [ts[i] for i in keep]
            self.draw_line(l.page, l, t, ts, right, justify=not final and not self._left)
        return True

    def ins(self, page, x, y, t, st):
        f, path, alias = self.font(st[0])
        k = self.k.get(norm_font(st[0]), 1.0)
        c = st[2]
        if len(st) > 3: y = y - st[3]  # superskrip
        page.insert_text((x, y), t, fontname=alias, fontfile=path, fontsize=st[1],
                         morph=(fitz.Point(x, y), fitz.Matrix(k, 1)),
                         color=((c >> 16) / 255, ((c >> 8) & 255) / 255, (c & 255) / 255))
        return f.text_length(t, st[1]) * k

    def breaks(self, toks, region, right, last_is_end):
        """Pecah token ke tepat len(region) baris (baris akhir boleh kosong bila akhir paragraf),
        minimalkan kerenggangan. DP sederhana."""
        n, L = len(toks), len(region)
        right0 = right
        if getattr(self, "_greedy", False) and L > 1:
            right = max(l.x1 for l in region[:-1])
        if (getattr(self, "_left", False) or getattr(self, "_greedy", False)) and True:
            # teks rata kiri (tidak rata kanan): isi tiap baris sepenuh mungkin (serakah), seperti aslinya
            out, i = [], 0
            for j in range(L):
                avail = right - region[j].x0
                k = i
                while k < n and self.tok_width(toks[i:k + 1]) <= avail + 0.3:
                    k += 1
                if k == i and i < n: k = i + 1
                out.append(toks[i:k]); i = k
            if i >= n and (last_is_end or getattr(self, "_left", False)):
                self._last_cost = 0.0
                return out
            right = right0
        INF = float("inf")
        best = {(0, 0): (0.0, None)}
        for j in range(L):
            avail = right - region[j].x0
            for i in range(n + 1):
                if (i, j) not in best: continue
                cost0 = best[(i, j)][0]
                if i == n:
                    if last_is_end:  # baris sisa dibiarkan kosong
                        key = (n, j + 1)
                        if key not in best or best[key][0] > cost0 + 15:
                            best[key] = (cost0 + 15, (i, j))
                    continue
                for k in range(i + 1, n + 1):
                    if k > i + 1 and toks[k - 1][2] is False and False:
                        pass
                    w = self.tok_width(toks[i:k], shrink=True)
                    if w > avail + 0.3 and k > i + 1:
                        break
                    nat = self.tok_width(toks[i:k])
                    lastline = (k == n and j == L - 1)
                    if lastline and last_is_end:
                        c = 0.0
                    else:
                        c = ((avail - nat) / avail) ** 2 * 400 if nat < avail else ((nat - avail) / avail) ** 2 * 300
                    key = (k, j + 1)
                    if key not in best or best[key][0] > cost0 + c:
                        best[key] = (cost0 + c, (i, j))
        if (n, L) not in best:
            return None
        self._last_cost = best[(n, L)][0]
        out, key = [], (n, L)
        while key != (0, 0):
            prev = best[key][1]
            out.append(toks[prev[0]:key[0]])
            key = prev
        return out[::-1]

    def tok_width(self, toks, shrink=False):
        t, s = toks_to_line(toks)
        w = self.width(t, s)
        if shrink:  # spasi boleh menyusut seperti hasil typesetter asli
            nsp = t.count(" ")
            if nsp:
                w -= 0.4 * nsp * self.font(s[0][0])[0].text_length(" ", s[0][1])
        return w

    def draw_line(self, page, l, t, ts, right, justify):
        words, cur, cs = [], "", []
        for ch, s in zip(t, ts):
            if ch == " ":
                if cur: words.append((cur, cs)); cur, cs = "", []
            else:
                cur += ch; cs.append(s)
        if cur: words.append((cur, cs))
        wsum = sum(self.width(w, s) for w, s in words)
        sp = self.font(words[0][1][0][0])[0].text_length(" ", words[0][1][0][1])
        gap = sp
        if justify and len(words) > 1:
            gap = (right - l.x0 - wsum) / (len(words) - 1)
        x = l.x0
        for wi, (w, s) in enumerate(words):
            rs = runs(w, s)
            for ri, (rt, st) in enumerate(rs):
                # spasi eksplisit di akhir kata supaya teks tetap bisa disalin/dicari dengan benar
                tail = " " if (ri == len(rs) - 1 and wi < len(words) - 1) else ""
                x += self.ins(page, x, l.y, rt + tail, st) - (self.width(" ", [st]) if tail else 0)
            x += gap

    def draw_center(self, page, l, t, ts, left_margin, right, y=None):
        y = l.y if y is None else y
        # letter-spacing asal = (lebar asli - lebar natural) / (jumlah char - 1)
        orig_nat = self.width(l.text, l.style)
        n = len(l.text)
        ls = ((l.x1 - l.x0) - orig_nat) / (n - 1) if n > 1 else 0
        w = self.width(t, ts) + ls * (len(t) - 1)
        x = (left_margin + right) / 2 - w / 2
        if abs(ls) < 0.03 * l.size:
            # tanpa letter-spacing berarti: tulis per potongan gaya, bukan per huruf (teks tetap terbaca utuh)
            for rt, st in runs(t, ts):
                x += self.ins(page, x, y, rt, st)
            return
        for ch, st in zip(t, ts):
            x += self.ins(page, x, y, ch, st) + ls


def tokens(text, style):
    """Pecah jadi token; boleh patah setelah '-' atau '—' di dalam kata."""
    toks, cur, cs, glue = [], "", [], False
    def push(g_next):
        nonlocal cur, cs
        if cur: toks.append((cur, cs, glue_state[0]))
        cur, cs = "", []
        glue_state[0] = g_next
    glue_state = [True]
    for ch, s in zip(text, style):
        if ch == " ":
            push(True)
        else:
            cur += ch; cs.append(s)
            if ch in "-—" and len(cur) > 1:
                push(False)
    push(True)
    return toks


def toks_to_line(toks):
    t, s = "", []
    for i, (w, ws, sp) in enumerate(toks):
        if i and sp:
            t += " "; s.append(ws[0])
        t += w; s += ws
    return (t, s)


def map_style(old, ost, new):
    """Gaya per karakter teks baru: karakter yang sama dengan teks lama mewarisi
    gayanya; sisipan mengikuti gaya karakter sebelumnya (atau sesudahnya di awal).
    Kata baru yang menggantikan kata tebal di tengah kalimat tidak ikut tebal
    kecuali seluruh teks lama bergaya sama."""
    import difflib
    out = [None] * len(new)
    sm = difflib.SequenceMatcher(None, old, new, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for d in range(i2 - i1):
                out[j1 + d] = ost[i1 + d]
    # isi kekosongan: pakai gaya karakter teks lama yang paling umum di sekitar (bukan dominan khusus)
    from collections import Counter
    common = Counter(ost).most_common(1)[0][0]
    inserted = [o is None for o in out]
    for j in range(len(new)):
        if out[j] is None:
            prev = out[j - 1] if j else None
            out[j] = prev if (prev is not None and prev == common) else common
    # kata yang setengah gaya: samakan per kata dengan gaya mayoritas karakternya
    i = 0
    while i < len(new):
        if new[i] == " ":
            i += 1; continue
        j = i
        while j < len(new) and new[j] != " ": j += 1
        if any(inserted[i:j]):
            c = Counter(out[i:j]).most_common(1)[0][0]
            for q in range(i, j):
                if inserted[q] or new[q].isalnum(): out[q] = c
        i = j
    return out


def runs(text, style):
    out, cur, cs = [], "", None
    for ch, s in zip(text, style):
        if s != cs and cur:
            out.append((cur, cs)); cur = ""
        cur += ch; cs = s
    if cur: out.append((cur, cs))
    return out


if __name__ == "__main__":
    src, dst, ej = sys.argv[1:4]
    dirs = FONT_DIRS + sys.argv[4:]
    edits = json.load(open(ej))
    d = Doc(src, dirs)
    done = d.apply(edits)
    miss = [edits[i].get("old", edits[i].get("line_re", "")) for i, n in done.items() if n == 0]
    d.doc.subset_fonts()
    d.doc.save(dst, garbage=4, deflate=True)
    print(f"{os.path.basename(src)}: {sum(1 for n in done.values() if n)}/{len(edits)} edit diterapkan, halaman: {sorted(set(p for p, _ in d.log))}")
    for m in miss:
        print("  TIDAK KETEMU:", m[:90])
