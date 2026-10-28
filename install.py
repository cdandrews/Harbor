#!/usr/bin/env python3
"""Install Harbor as a macOS boot service. Run with sudo and a working Python 3.9+."""
import argparse
import json
import os
from pathlib import Path
import plistlib
import pwd
import shutil
import subprocess
import sys

LABEL = 'local.harbor.monitor'
BASE = Path('/Library/Application Support/Harbor')
PLIST = Path('/Library/LaunchDaemons')/(LABEL+'.plist')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--user', default=os.environ.get('SUDO_USER'))
    parser.add_argument('--stop', action='store_true', help='Disable service; preserve app and all recorded data')
    args=parser.parse_args()
    if sys.platform!='darwin' or os.geteuid()!=0:
        parser.error('Run on the Mac mini with sudo, using a working Python 3.9 or newer.')
    if args.stop:
        subprocess.run(['/bin/launchctl','bootout','system',str(PLIST)],check=False)
        subprocess.run(['/bin/launchctl','disable','system/'+LABEL],check=True)
        print('Harbor stopped and disabled. App and history preserved at '+str(BASE))
        return
    if sys.version_info < (3,9):
        parser.error('Python 3.9 or newer is required.')
    if not args.user or args.user=='root':
        parser.error('Specify your regular Mac account with --user ACCOUNT.')
    user=pwd.getpwnam(args.user)
    source=Path(__file__).resolve().parent
    from harbor import DEFAULTS
    app=BASE/'app'
    data=BASE/'data'
    for folder in (BASE, app, data):
        folder.mkdir(parents=True,exist_ok=True)
    subprocess.run(['/bin/launchctl','bootout','system',str(PLIST)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    shutil.copy2(source/'harbor.py',app/'harbor.py')
    shutil.copytree(source/'web',app/'web',dirs_exist_ok=True)
    config=BASE/'config.json'
    if not config.exists():
        config.write_text(json.dumps(DEFAULTS,indent=2)+'\n')
    os.chown(data,user.pw_uid,user.pw_gid)
    os.chmod(data,0o750)
    # The daemon runs as the regular user, never root; app/config are root-owned.
    for path in (BASE,app,config,app/'harbor.py',app/'web',*(app/'web').iterdir()):
        os.chown(path,0,0)
        os.chmod(path,0o755 if path.is_dir() else 0o644)
    spec={'Label':LABEL,'ProgramArguments':[sys.executable,str(app/'harbor.py'),'--data',str(data),'--config',str(config)],
          'UserName':args.user,'RunAtLoad':True,'KeepAlive':True,'ThrottleInterval':15,
          'WorkingDirectory':str(app),'EnvironmentVariables':{'PYTHONUNBUFFERED':'1','PYTHONDONTWRITEBYTECODE':'1'},
          'StandardOutPath':'/dev/null','StandardErrorPath':str(data/'startup.log')}
    PLIST.write_bytes(plistlib.dumps(spec))
    os.chown(PLIST,0,0)
    os.chmod(PLIST,0o644)
    subprocess.run(['/bin/launchctl','enable','system/'+LABEL],check=True)
    subprocess.run(['/bin/launchctl','bootstrap','system',str(PLIST)],check=True)
    print('Harbor is installed and will start at boot, before login.')
    print('Open http://localhost:8787 on this Mac, or http://YOUR-MAC-MINI-IP:8787 on your home network.')
    print('History: '+str(data))

if __name__=='__main__':
    main()
