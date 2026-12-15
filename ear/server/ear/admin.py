"""ear-admin — operator CLI.

  ear-admin init                          create DB schema
  ear-admin token create <device_id>      issue a per-device bearer token (shown once)
  ear-admin token revoke <device_id>      revoke immediately (lost/stolen phone, F9)
  ear-admin pair <device_id>              new token + QR code: scan with the phone camera to configure the app
  ear-admin status                        JSON status snapshot
  ear-admin failed                        list gate-failed / failed chunks
  ear-admin retry <chunk_id> [--lang hi]  requeue a chunk (optionally forcing language)
  ear-admin release <chunk_id>            human decision: delete a quarantined chunk's audio now
  ear-admin enroll <audio> [...]          enroll the user's voiceprint (3-5 min clean speech)
  ear-admin upload <file> [--source test|ambient|call] [--counterparty X]   push a local file through ingest
  ear-admin query <text>                  search the capture index (summaries/commitments only)
  ear-admin ledger-check <phone_ledger.txt>  compare phone sha256 list vs server (Stage 2 zero-loss)
  ear-admin compare-lang <audio>          transcribe with hi / auto / en side by side (F12)
"""
from __future__ import annotations
import argparse, hashlib, json, sys, time
from datetime import datetime, timedelta
from pathlib import Path
from . import config, db, tokens


def _tok_file() -> Path:
    return config.cp("db", ".admin_test_token")


def cmd_upload(a):
    import httpx
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(config.cfg()["watchdog"]["timezone"])
    p = Path(a.file)
    data = p.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    from .transcribe import probe_duration
    dur = probe_duration(p)
    end = datetime.now(tz)
    start = end - timedelta(seconds=dur)
    dev = a.device
    tf = _tok_file()
    tok = tf.read_text().strip() if tf.exists() and dev == "mac-admin" else None
    if not tok:
        tok = tokens.create(dev, "admin test uploads")
        if dev == "mac-admin":
            tf.write_text(tok)
    form = {"device_id": dev, "source": a.source, "start_ts": start.isoformat(), "end_ts": end.isoformat(),
            "sha256": sha}
    if a.counterparty:
        form["counterparty"] = a.counterparty
    if a.bad_sha:
        form["sha256"] = "0" * 64
    r = httpx.post(f"http://127.0.0.1:{config.cfg()['server']['port']}/ear/v1/ingest", data=form,
                   files={"audio_chunk": (p.name, data, "audio/mp4")},
                   headers={"Authorization": f"Bearer {tok}"}, timeout=300)
    print(r.status_code, r.text)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ear-admin")
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("init")
    t = sp.add_parser("token"); t.add_argument("action", choices=["create", "revoke"]); t.add_argument("device_id")
    t.add_argument("--label", default=""); t.add_argument("--kind", default="phone", choices=["phone", "desktop", "ui"],
        help="ui = sign-in token for the AIOS Ear app in a browser (not a capture device)")
    pr = sp.add_parser("pair"); pr.add_argument("device_id", nargs="?", default="phone")
    pr.add_argument("--telegram", action="store_true", help="send the QR + copy-paste values to your Telegram")
    pm = sp.add_parser("pair-mac"); pm.add_argument("--device", default="laptop"); pm.add_argument("--target", default="my-laptop")
    mt = sp.add_parser("mcp-token", help="token for an MCP client (Claude Desktop/Code, Cursor…)"); mt.add_argument("client")
    sp.add_parser("status")
    sp.add_parser("failed")
    r = sp.add_parser("retry"); r.add_argument("chunk_id"); r.add_argument("--lang")
    r2 = sp.add_parser("release"); r2.add_argument("chunk_id")
    e = sp.add_parser("enroll"); e.add_argument("files", nargs="*"); e.add_argument("--add", action="store_true",
        help="append a print for another condition instead of replacing"); e.add_argument("--chunks", nargs="*", default=[],
        help="capture ids that are definitely the user (adds a phone-mic print from their quarantined audio)")
    u = sp.add_parser("upload"); u.add_argument("file"); u.add_argument("--source", default="test")
    u.add_argument("--counterparty"); u.add_argument("--device", default="mac-admin"); u.add_argument("--bad-sha", action="store_true")
    q = sp.add_parser("query"); q.add_argument("text", nargs="*"); q.add_argument("--counterparty", default="")
    q.add_argument("--days", type=int, default=30)
    lc = sp.add_parser("ledger-check"); lc.add_argument("file")
    cl = sp.add_parser("compare-lang"); cl.add_argument("file")
    a = ap.parse_args(argv)

    if not config.vault_ok():
        sys.exit("Vault / Capture-Private not mounted")
    db.init()
    if a.cmd == "init":
        print("ok", db.db_path())
    elif a.cmd == "token":
        if a.action == "create":
            tok = tokens.create(a.device_id, a.label, kind=a.kind)
            print(f"device_id: {a.device_id}\ntoken:     {tok}\n(shown once)")
        else:
            print("revoked" if tokens.revoke(a.device_id) else "no such device")
    elif a.cmd == "pair":
        import urllib.parse, qrcode
        s = config.cfg()["server"]
        tok = tokens.create(a.device_id, "phone")
        link = "aiosear://setup?" + urllib.parse.urlencode({
            "base": s["public_base"], "fallback": f"http://{s['bind_tailnet']}:{s['port']}/ear",
            "device": a.device_id, "token": tok})
        q = qrcode.QRCode(border=1)
        q.add_data(link)
        if a.telegram:
            from . import alerts
            import io
            buf = io.BytesIO(); qrcode.make(link).save(buf, format="PNG")
            ok1 = alerts.telegram_photo(buf.getvalue(), "AIOS Ear pairing: scan with the Android phone camera (from your laptop screen).")
            ok2 = alerts.telegram(
                "AIOS Ear manual pairing (if you can't scan): app → Server & device → Edit, paste these, Save, "
                f"then Test connection and Sync now.\n\nServer URL:\n{s['public_base']}\n\nFallback URL:\n"
                f"http://{s['bind_tailnet']}:{s['port']}/ear\n\nDevice id:\n{a.device_id}\n\nToken:\n{tok}\n\n"
                f"(Works only inside your tailnet. Revoke: ear-admin token revoke {a.device_id})")
            print("sent to Telegram" if ok1 and ok2 else "Telegram send FAILED — open @your_aios_bot and press Start, then retry")
            return
        q.print_ascii(invert=True)
        print(f"\nScan with the Android phone camera (AIOS Ear must be installed). Or open this link on the phone:\n{link}\n"
              f"Any previous token for {a.device_id} is now revoked.")
    elif a.cmd == "pair-mac":
        import shutil, subprocess, tempfile
        s = config.cfg()["server"]
        app = Path(__file__).resolve().parents[2] / "mac" / "release" / "AIOS Ear.app"
        if not app.exists():
            sys.exit("build it first: mac/build-app.sh")
        tok = tokens.create(a.device, "laptop meeting capture", kind="desktop")
        with tempfile.TemporaryDirectory() as td:
            b = Path(td) / "AIOS-Ear-Mac"
            b.mkdir()
            shutil.copytree(app, b / "AIOS Ear.app", symlinks=True)
            (b / "config.json").write_text(json.dumps({"base": s["public_base"], "fallback": f"http://{s['bind_tailnet']}:{s['port']}/ear",
                                                       "device_id": a.device, "token": tok}))
            inst = b / "install.command"
            inst.write_text("""#!/bin/zsh
# AIOS Ear for Mac — installer. Double-click (first time: right-click → Open).
cd "${0:A:h}"
pkill -x AIOSEarMac 2>/dev/null; sleep 1; pkill -9 -x AIOSEarMac 2>/dev/null
rm -rf "/Applications/AIOS Ear.app"
cp -R "AIOS Ear.app" /Applications/
xattr -dr com.apple.quarantine "/Applications/AIOS Ear.app" 2>/dev/null
mkdir -p "$HOME/Library/Application Support/AIOSEarMac"
cp config.json "$HOME/Library/Application Support/AIOSEarMac/config.json"
chmod 600 "$HOME/Library/Application Support/AIOSEarMac/config.json"
rm -f config.json
open "/Applications/AIOS Ear.app"
echo
echo "AIOS Ear is in your menu bar (ear icon)."
echo "Allow: Microphone, and Screen & System Audio Recording (System Settings → Privacy & Security)."
echo "If an old 'AIOS Ear' entry is listed there, remove it (−) and add the new one."
echo "Then quit and reopen AIOS Ear from the menu bar so the permission takes effect."
echo "From this version on, updates keep these permissions (stable signing identity)."
""")
            inst.chmod(0o755)
            z = Path(td) / "AIOS-Ear-Mac.zip"
            subprocess.run(["ditto", "-c", "-k", "--keepParent", str(b), str(z)], check=True)
            out = config.cp("apk") / "AIOS-Ear-Mac.zip"
            shutil.copy(z, out)
            r = subprocess.run(["tailscale", "file", "cp", str(z), f"{a.target}:"], capture_output=True, text=True)
            print("taildrop:", "sent to " + a.target if r.returncode == 0 else "FAILED " + r.stderr.strip()[:200])
            from . import alerts
            ok = alerts.telegram_document(z.read_bytes(), "AIOS-Ear-Mac.zip",
                "AIOS Ear for Mac: unzip on the laptop, right-click install.command → Open. Contains your laptop's pairing token — don't forward.")
            print("telegram:", ok, "| copy:", out)
    elif a.cmd == "mcp-token":
        from . import connect
        r = connect.create(a.client, a.client if a.client in connect.TOOLS else "other")
        print(f"connection: {r['id']}   (key shown once)\n\nONE LINK (key inside):\n  {r['one_link']}\n\n"
              f"URL + HEADER:\n  {r['url']}\n  {r['header']}\n\nClaude Code:\n  {r['claude-code']}\n\n"
              f"Claude Desktop (claude_desktop_config.json):\n{r['claude-desktop']}\n\nCursor (~/.cursor/mcp.json):\n{r['cursor']}\n\n"
              f"Revoke: ear-admin token revoke {r['id']}   (or the Connect page in the app)")
    elif a.cmd == "status":
        from .server import status_snapshot
        print(json.dumps(status_snapshot(), indent=1, default=str))
    elif a.cmd == "failed":
        with db.conn() as c:
            for r in c.execute("SELECT id, source, status, audio_state, last_error, audio_duration_s FROM chunks "
                               "WHERE status IN ('failed','gate_failed') ORDER BY received_at DESC LIMIT 50"):
                print(dict(r))
    elif a.cmd == "retry":
        ch = db.get_chunk(a.chunk_id)
        if not ch or ch["audio_state"] == "deleted":
            sys.exit("chunk missing or audio already deleted")
        meta = json.loads(ch.get("meta_json") or "{}")
        if a.lang:
            meta["language"] = a.lang
        db.update_chunk(a.chunk_id, status="received", attempts=0, next_try=None, meta_json=json.dumps(meta))
        print("requeued")
    elif a.cmd == "release":
        from .worker import _delete_audio
        ch = db.get_chunk(a.chunk_id)
        _delete_audio(a.chunk_id, ch["audio_path"], "released by operator")
        print("audio deleted")
    elif a.cmd == "enroll":
        from .diarize import enroll
        files = [Path(f) for f in a.files]
        for cid in a.chunks:
            ch = db.get_chunk(cid) or {}
            if ch.get("audio_state") != "quarantine":
                sys.exit(f"{cid}: audio not available (state={ch.get('audio_state')})")
            files.append(Path(ch["audio_path"]))
        print(json.dumps(enroll(files, add=a.add or bool(a.chunks))))
    elif a.cmd == "upload":
        cmd_upload(a)
    elif a.cmd == "query":
        from .index import search
        print(json.dumps(search(" ".join(a.text), a.counterparty, a.days), indent=1, ensure_ascii=False))
    elif a.cmd == "ledger-check":
        rows = [l.split() for l in Path(a.file).read_text().splitlines() if l.strip()]
        phone = {r[0].lower() for r in rows if len(r) < 2 or r[1] == "uploaded"}   # pending ones aren't expected yet
        with db.conn() as c:
            server = {r[0] for r in c.execute("SELECT sha256 FROM chunks")}
        missing = phone - server
        print(json.dumps({"phone_total": len(rows), "phone_uploaded": len(phone), "server_matched": len(phone & server), "missing_on_server": sorted(missing)}, indent=1))
    elif a.cmd == "compare-lang":
        import tempfile
        from .transcribe import to_wav, run_whisper
        with tempfile.TemporaryDirectory() as td:
            wav = to_wav(Path(a.file), Path(td))
            for lang in ("hi", "auto", "en"):
                t0 = time.time()
                tr = run_whisper(wav, language=lang)
                print(f"\n=== -l {lang}  (detected {tr['language']}, {time.time() - t0:.1f}s) ===\n{tr['text']}")


if __name__ == "__main__":
    main()
