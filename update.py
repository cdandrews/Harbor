#!/usr/bin/env python3
"""Apply only the internet-focused history and chart update to an existing installation."""
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import time

base=Path('/Library/Application Support/Harbor')
source=Path(__file__).resolve().parent
if os.geteuid()!=0:
    raise SystemExit('Run this update with sudo.')
config_path=base/'config.json'
config=json.loads(config_path.read_text())
backup=base/'backups'/time.strftime('%Y%m%d-%H%M%S')
backup.mkdir(parents=True)
shutil.copytree(base/'app',backup/'app')
shutil.copy2(config_path,backup/'config.json')
with sqlite3.connect(str(base/'data/harbor.sqlite3')) as original, sqlite3.connect(str(backup/'harbor.sqlite3')) as saved:
    original.backup(saved)
subprocess.run(['/bin/launchctl','bootout','system/local.harbor.monitor'],check=True)
try:
    for relative in ('harbor.py','web/index.html','web/app.js','web/style.css'):
        dest=base/'app'/relative
        shutil.copyfile(source/relative,dest)
        os.chown(dest,0,0)
        os.chmod(dest,0o644)
except Exception:
    shutil.copytree(backup/'app',base/'app',dirs_exist_ok=True)
    shutil.copy2(backup/'config.json',config_path)
    raise
finally:
    command=['/bin/launchctl','bootstrap','system','/Library/LaunchDaemons/local.harbor.monitor.plist']
    for attempt in range(5):
        result=subprocess.run(command,capture_output=True,text=True)
        if result.returncode==0:
            break
        time.sleep(2)
    else:
        raise RuntimeError('Harbor restart failed: '+result.stderr)
print('Updated: internet-focused history, outage router checks, DNS background checks and chart details. History retained.')
print('Backup:',backup)
