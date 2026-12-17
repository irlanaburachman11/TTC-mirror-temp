import concurrent.futures, json, math, os, re, shutil, subprocess, time, urllib.request, urllib.error
from pathlib import Path
from urllib.parse import urljoin

# SPEC format: "<repo_name>:<start_n>:<end_n>"
repo_name, start_s, end_s = os.environ["SPEC"].split(":")
start_n, end_n = int(start_s), int(end_s)
owner = "irlanaburachman11"
email = "242733640+irlanaburachman11@users.noreply.github.com"
course_sku = "ZV1810"
quality_pref = int("720")
token = os.environ["TARGET_TOKEN"]
dst_url = f"https://x-access-token:{token}@github.com/{owner}/{repo_name}.git"
base_env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
no_fetch_env = {**base_env, "GIT_NO_LAZY_FETCH": "1"}
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}


def gh_api(path):
    for attempt in range(1, 6):
        try:
            req = urllib.request.Request(
                f"https://api.github.com{path}",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                    "User-Agent": "ttc-cloud-slicer",
                },
            )
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code in (404, 409) or attempt == 5:
                raise
            time.sleep(3 * attempt)


def run(cmd, cwd=None, env=None, timeout=360):
    r = subprocess.run(cmd, cwd=cwd, env=env or no_fetch_env, text=True, capture_output=True, timeout=timeout)
    if r.returncode != 0:
        err = (r.stderr or "").replace(token, "***")
        out = (r.stdout or "").replace(token, "***")
        raise RuntimeError(f"Git failed ({' '.join(cmd[:4])}): {out[-300:]} {err[-500:]}")
    return r.stdout.strip()


def fetch_text(url):
    for a in range(1, 6):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                return r.geturl(), r.read().decode("utf-8", errors="ignore")
        except Exception:
            if a == 5:
                raise
            time.sleep(2 * a)


def download_bytes(url):
    for a in range(1, 6):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=180) as r:
                return r.read()
        except Exception:
            if a == 5:
                raise
            time.sleep(3 * a)


def download_to(url, dst: Path):
    for a in range(1, 6):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r, open(dst, "wb") as f:
                shutil.copyfileobj(r, f, length=256 * 1024)
            return dst.name
        except Exception:
            if a == 5:
                raise
            time.sleep(2 * a)


def pick_variant(master_txt, target_height):
    """Pilih varian video yang paling cocok dengan resolusi target (720/480/360) atau tertinggi."""
    lines = [ln.strip() for ln in master_txt.splitlines() if ln.strip()]
    variants = []
    for i, ln in enumerate(lines):
        if ln.startswith("#EXT-X-STREAM-INF:") and i + 1 < len(lines) and not lines[i + 1].startswith("#"):
            bw_m = re.search(r"BANDWIDTH=(\d+)", ln)
            res_m = re.search(r"RESOLUTION=(\d+)x(\d+)", ln)
            bw = int(bw_m.group(1)) if bw_m else 0
            h = int(res_m.group(2)) if res_m else 0
            variants.append((h, bw, ln, lines[i + 1]))
    assert variants, "Tidak ditemukan varian #EXT-X-STREAM-INF di master playlist!"

    # Prioritas 1: tinggi exact match (misal 720)
    exact = [v for v in variants if v[0] == target_height]
    if exact:
        exact.sort(key=lambda x: x[1], reverse=True)
        return exact[0]
    # Prioritas 2: tertinggi yang <= target_height
    under = [v for v in variants if 0 < v[0] <= target_height]
    if under:
        under.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return under[0]
    # Fallback: bandwidth tertinggi
    variants.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return variants[0]


def process_media_playlist(pl_url: str, out_dir: Path, prefix: str, m3u8_name: str):
    """Auto-deteksi 3 format HLS (CMAF Byte-Range, CMAF Discrete, MPEG-TS) -> output 100% CORS-safe!"""
    pl_final, pl_txt = fetch_text(pl_url)
    if "#EXT-X-KEY:" in pl_txt and "METHOD=NONE" not in pl_txt:
        raise RuntimeError(f"Stream terenkripsi (#EXT-X-KEY) tidak didukung: {pl_url}")

    map_m = re.search(r'#EXT-X-MAP:URI="([^"]+)"(?:,BYTERANGE="(\d+)@(\d+)")?', pl_txt)
    has_map = map_m is not None
    has_byterange = "#EXT-X-BYTERANGE:" in pl_txt
    seg_ext = "m4s" if has_map else "ts"

    # Format A: Byte-Range (CMAF atau TS) -> download 1 file, potong byte eksak!
    if has_byterange:
        segments = []
        cur_dur = None
        cur_br = None
        next_off = 0
        media_uri = map_m.group(1) if map_m else None
        for raw in pl_txt.splitlines():
            ln = raw.strip()
            if ln.startswith("#EXTINF:"):
                cur_dur = float(ln.split(":", 1)[1].split(",", 1)[0])
            elif ln.startswith("#EXT-X-BYTERANGE:"):
                br = ln.split(":", 1)[1].strip()
                if "@" in br:
                    blen, boff = br.split("@", 1)
                    cur_br = (int(blen), int(boff))
                    next_off = int(boff) + int(blen)
                else:
                    blen = int(br)
                    cur_br = (blen, next_off)
                    next_off += blen
            elif ln and not ln.startswith("#") and cur_dur is not None and cur_br is not None:
                if not media_uri:
                    media_uri = ln
                segments.append((cur_dur, cur_br[0], cur_br[1]))
                cur_dur = None
                cur_br = None
        assert segments and media_uri, f"Playlist byte-range kosong: {pl_url}"

        raw_data = download_bytes(urljoin(pl_final, media_uri))
        created = []
        max_dur = max(math.ceil(d) for d, _, _ in segments)
        lines = [
            "#EXTM3U",
            "#EXT-X-VERSION:6" if has_map else "#EXT-X-VERSION:3",
            f"#EXT-X-TARGETDURATION:{max_dur}",
            "#EXT-X-MEDIA-SEQUENCE:0",
            "#EXT-X-PLAYLIST-TYPE:VOD",
            "#EXT-X-INDEPENDENT-SEGMENTS",
        ]
        if map_m:
            init_name = f"{prefix}_init.mp4"
            init_len = int(map_m.group(2)) if map_m.group(2) else 0
            init_off = int(map_m.group(3)) if map_m.group(3) else 0
            (out_dir / init_name).write_bytes(raw_data[init_off : init_off + init_len])
            lines.append(f'#EXT-X-MAP:URI="{init_name}"')
            created.append(init_name)

        for idx, (dur, blen, boff) in enumerate(segments):
            seg_name = f"{prefix}_{idx:04d}.{seg_ext}"
            (out_dir / seg_name).write_bytes(raw_data[boff : boff + blen])
            lines.append(f"#EXTINF:{dur:.4f},")
            lines.append(seg_name)
            created.append(seg_name)
        del raw_data
        lines.append("#EXT-X-ENDLIST")
        (out_dir / m3u8_name).write_text("\n".join(lines) + "\n", encoding="utf-8")
        created.append(m3u8_name)
        return created, len(segments), f"byterange-{seg_ext}"

    # Format B & C: Discrete segments (CMAF .m4s atau MPEG-TS .ts) -> download paralel 24 thread!
    segs = []
    cur_dur = None
    for raw in pl_txt.splitlines():
        ln = raw.strip()
        if ln.startswith("#EXTINF:"):
            cur_dur = float(ln.split(":", 1)[1].split(",", 1)[0])
        elif ln and not ln.startswith("#") and cur_dur is not None:
            segs.append((cur_dur, urljoin(pl_final, ln)))
            cur_dur = None
    assert segs, f"Tidak ditemukan segmen di playlist discrete: {pl_url}"

    tasks = []
    created = []
    max_dur = max(math.ceil(d) for d, _ in segs)
    lines = [
        "#EXTM3U",
        "#EXT-X-VERSION:6" if has_map else "#EXT-X-VERSION:3",
        f"#EXT-X-TARGETDURATION:{max_dur}",
        "#EXT-X-MEDIA-SEQUENCE:0",
        "#EXT-X-PLAYLIST-TYPE:VOD",
        "#EXT-X-INDEPENDENT-SEGMENTS",
    ]
    if map_m:
        init_name = f"{prefix}_init.mp4"
        tasks.append((urljoin(pl_final, map_m.group(1)), out_dir / init_name))
        lines.append(f'#EXT-X-MAP:URI="{init_name}"')
        created.append(init_name)

    for idx, (dur, seg_url) in enumerate(segs):
        seg_name = f"{prefix}_{idx:04d}.{seg_ext}"
        tasks.append((seg_url, out_dir / seg_name))
        lines.append(f"#EXTINF:{dur:.4f},")
        lines.append(seg_name)
        created.append(seg_name)
    lines.append("#EXT-X-ENDLIST")

    with concurrent.futures.ThreadPoolExecutor(max_workers=24) as pool:
        futs = [pool.submit(download_to, u, d) for u, d in tasks]
        for f in futs:
            f.result()

    (out_dir / m3u8_name).write_text("\n".join(lines) + "\n", encoding="utf-8")
    created.append(m3u8_name)
    return created, len(segs), f"discrete-{seg_ext}"


# Cek lecture mana yang sudah benar-benar lengkap (ada master.m3u8 + segmen pertama!)
has_remote_head = False
existing_paths = set()
try:
    dst_tree = gh_api(f"/repos/{owner}/{repo_name}/git/trees/main?recursive=1")
    existing_paths = {it["path"] for it in dst_tree.get("tree", []) if it.get("type") == "blob"}
    has_remote_head = True
except urllib.error.HTTPError as e:
    if e.code not in (404, 409):
        raise

workdir = Path("workrepo").resolve()


def configure_repo():
    for k, v in [
        ("core.compression", "0"),
        ("pack.compression", "0"),
        ("pack.window", "0"),
        ("pack.depth", "0"),
        ("http.postBuffer", "524288000"),
        ("http.version", "HTTP/1.1"),
        ("user.name", owner),
        ("user.email", email),
    ]:
        run(["git", "config", k, v], cwd=workdir, timeout=60)


def prepare_ws(remote_exists):
    if workdir.exists():
        shutil.rmtree(workdir)
    if remote_exists:
        run([
            "git", "clone", "--depth=1", "--filter=blob:none", "--no-checkout",
            "--single-branch", "--branch", "main", dst_url, str(workdir)
        ], cwd=workdir.parent, env=base_env, timeout=180)
        configure_repo()
        run(["git", "read-tree", "HEAD"], cwd=workdir, timeout=60)
    else:
        workdir.mkdir(parents=True)
        run(["git", "init", "-b", "main"], cwd=workdir, timeout=60)
        configure_repo()
        run(["git", "remote", "add", "origin", dst_url], cwd=workdir, timeout=60)


t_all = time.monotonic()
in_ws = 0

for lec_num in range(start_n, end_n + 1):
    folder = f"L{lec_num:02d}"
    already_ok = (
        f"{folder}/master.m3u8" in existing_paths
        and (f"{folder}/v_0000.m4s" in existing_paths or f"{folder}/v_0000.ts" in existing_paths)
    )
    if already_ok:
        print(f"[{repo_name}] {folder} sudah lengkap di GitHub, skip.")
        continue

    t_lec = time.monotonic()
    sku = f"{course_sku}-L{lec_num:02d}"
    entry_url = f"https://link.theplatform.com/s/jESqeC/media/guid/2661884195/{sku}?formats=m3u"
    master_url, master_txt = fetch_text(entry_url)

    if in_ws == 0 or in_ws >= 2:
        prepare_ws(has_remote_head)
        in_ws = 0

    out_dir = workdir / folder
    out_dir.mkdir(parents=True, exist_ok=True)

    # Cek apakah master playlist punya #EXT-X-STREAM-INF atau langsung media playlist
    if "#EXT-X-STREAM-INF:" in master_txt:
        h, best_bw, best_inf, best_uri = pick_variant(master_txt, quality_pref)
        video_pl_url = urljoin(master_url, best_uri)
        v_files, nv, v_mode = process_media_playlist(video_pl_url, out_dir, "v", "video.m3u8")

        audio_m = re.search(r'#EXT-X-MEDIA:TYPE=AUDIO[^\n]*URI="([^"]+)"', master_txt)
        a_files, na, a_mode = [], 0, "muxed"
        if audio_m:
            audio_pl_url = urljoin(master_url, audio_m.group(1))
            a_files, na, a_mode = process_media_playlist(audio_pl_url, out_dir, "a", "audio.m3u8")

        codecs_m = re.search(r'CODECS="([^"]+)"', best_inf)
        codecs_val = codecs_m.group(1) if codecs_m else "avc1.4D401F,mp4a.40.5"
        res_m = re.search(r"RESOLUTION=([0-9x]+)", best_inf)
        res_val = res_m.group(1) if res_m else f"{h}p"
        avg_m = re.search(r"AVERAGE-BANDWIDTH=(\d+)", best_inf)
        avg_part = f",AVERAGE-BANDWIDTH={avg_m.group(1)}" if avg_m else ""

        m_lines = ["#EXTM3U", "#EXT-X-VERSION:6", "#EXT-X-INDEPENDENT-SEGMENTS"]
        if a_files:
            m_lines.append(
                '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="AUDIOGROUP",LANGUAGE="en",NAME="English",DEFAULT=YES,AUTOSELECT=YES,CHANNELS="2",URI="audio.m3u8"'
            )
            m_lines.append(
                f'#EXT-X-STREAM-INF:BANDWIDTH={best_bw}{avg_part},CODECS="{codecs_val}",RESOLUTION={res_val},AUDIO="AUDIOGROUP"'
            )
        else:
            m_lines.append(
                f'#EXT-X-STREAM-INF:BANDWIDTH={best_bw}{avg_part},CODECS="{codecs_val}",RESOLUTION={res_val}'
            )
        m_lines.append("video.m3u8")
        (out_dir / "master.m3u8").write_text("\n".join(m_lines) + "\n", encoding="utf-8")
        rel_files = [f"{folder}/{fn}" for fn in (v_files + a_files + ["master.m3u8"])]
        mode_summary = f"{v_mode}/{a_mode} ({nv}v+{na}a)"
    else:
        v_files, nv, v_mode = process_media_playlist(master_url, out_dir, "v", "video.m3u8")
        master_out = "#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-STREAM-INF:BANDWIDTH=2000000\nvideo.m3u8\n"
        (out_dir / "master.m3u8").write_text(master_out, encoding="utf-8")
        rel_files = [f"{folder}/{fn}" for fn in (v_files + ["master.m3u8"])]
        mode_summary = f"{v_mode} ({nv} segs)"

    if not has_remote_head and not (workdir / "README.md").exists():
        (workdir / "README.md").write_text("hello world\n", encoding="utf-8")
        rel_files.append("README.md")

    run(["git", "add", "-f", "--", *rel_files], cwd=workdir, timeout=240)
    tree_sha = run(["git", "write-tree", "--missing-ok"], cwd=workdir, timeout=120)
    msg = f"Add {sku} HLS ({mode_summary}, pure-Python)"
    if has_remote_head:
        parent_sha = run(["git", "rev-parse", "HEAD"], cwd=workdir, timeout=60)
        commit_sha = run(["git", "commit-tree", tree_sha, "-p", parent_sha, "-m", msg], cwd=workdir, timeout=120)
        run(["git", "update-ref", "refs/heads/main", commit_sha, parent_sha], cwd=workdir, timeout=60)
    else:
        commit_sha = run(["git", "commit-tree", tree_sha, "-m", msg], cwd=workdir, timeout=120)
        run(["git", "update-ref", "refs/heads/main", commit_sha], cwd=workdir, timeout=60)

    for a in range(1, 7):
        try:
            run(["git", "push", "origin", "main"], cwd=workdir, timeout=360)
            break
        except Exception as exc:
            if a == 6:
                raise
            wait = min(60, 5 * a)
            print(f"[{repo_name}] Retry {a}/6 push {folder}: {exc} (tunggu {wait}s)")
            time.sleep(wait)

    has_remote_head = True
    in_ws += 1
    shutil.rmtree(out_dir, ignore_errors=True)
    print(f"[{repo_name}] {folder} OK | {mode_summary} | {len(rel_files)} files | {time.monotonic()-t_lec:.1f}s")

print(f"[{repo_name}] SELESAI 100% L{start_n:02d}-L{end_n:02d} dalam {time.monotonic()-t_all:.1f}s!")
