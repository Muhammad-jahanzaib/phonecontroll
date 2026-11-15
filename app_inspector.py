#!/usr/bin/env python3
"""
App Inspector for PhoneDesk (Phase 2): list, launch and force-stop apps.

Readable names: Android does not expose an app's display label over ADB
without pulling and parsing its APK. Names here come from a table of
well-known packages, otherwise they are derived from the package name
(`name_source` says which: "known" or "derived").
"""

import logging
import re
import subprocess

from flask import Blueprint, jsonify, request

logger = logging.getLogger(__name__)

inspector_bp = Blueprint('inspector', __name__)

PACKAGE_RE = re.compile(r'^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z0-9_]+)+$')

KNOWN_APPS = {
    'com.android.chrome': 'Chrome',
    'com.android.settings': 'Settings',
    'com.android.vending': 'Play Store',
    'com.google.android.youtube': 'YouTube',
    'com.google.android.gm': 'Gmail',
    'com.google.android.apps.maps': 'Google Maps',
    'com.google.android.apps.photos': 'Google Photos',
    'com.google.android.apps.docs': 'Google Drive',
    'com.google.android.apps.messaging': 'Messages',
    'com.google.android.googlequicksearchbox': 'Google',
    'com.google.android.apps.youtube.music': 'YouTube Music',
    'com.google.android.calendar': 'Google Calendar',
    'com.google.android.keep': 'Google Keep',
    'com.google.android.apps.translate': 'Google Translate',
    'com.google.android.apps.tachyon': 'Google Meet',
    'com.google.android.apps.nbu.files': 'Files by Google',
    'com.whatsapp': 'WhatsApp',
    'com.whatsapp.w4b': 'WhatsApp Business',
    'com.facebook.katana': 'Facebook',
    'com.facebook.lite': 'Facebook Lite',
    'com.facebook.orca': 'Messenger',
    'com.instagram.android': 'Instagram',
    'com.instagram.barcelona': 'Threads',
    'com.zhiliaoapp.musically': 'TikTok',
    'com.ss.android.ugc.trill': 'TikTok',
    'com.twitter.android': 'X',
    'com.snapchat.android': 'Snapchat',
    'org.telegram.messenger': 'Telegram',
    'com.linkedin.android': 'LinkedIn',
    'com.pinterest': 'Pinterest',
    'com.reddit.frontpage': 'Reddit',
    'com.discord': 'Discord',
    'com.spotify.music': 'Spotify',
    'com.netflix.mediaclient': 'Netflix',
    'com.amazon.mShop.android.shopping': 'Amazon Shopping',
    'com.einnovation.temu': 'Temu',
    'com.ebay.mobile': 'eBay',
    'com.alibaba.aliexpresshd': 'AliExpress',
    'com.daraz.android': 'Daraz',
    'com.microsoft.office.outlook': 'Outlook',
    'com.microsoft.teams': 'Microsoft Teams',
    'com.skype.raider': 'Skype',
    'us.zoom.videomeetings': 'Zoom',
    'com.slack': 'Slack',
    'com.payoneer.android': 'Payoneer',
    'com.truecaller': 'Truecaller',
    'com.opera.browser': 'Opera',
    'org.mozilla.firefox': 'Firefox',
    'com.github.uiautomator': 'UIAutomator helper',
    'com.openai.chatgpt': 'ChatGPT',
    'com.zzkko': 'SHEIN',
    'com.expressvpn.vpn': 'ExpressVPN',
    'com.scheler.superproxy': 'Super Proxy',
    'com.nayapay.app': 'NayaPay',
    'pk.com.telenor.phoenix': 'Easypaisa',
    'com.sec.android.app.clockpackage': 'Clock',
    'com.sec.android.app.popupcalculator': 'Calculator',
    'com.sec.android.app.voicenote': 'Voice Recorder',
    'com.sec.android.app.shealth': 'Samsung Health',
    'com.sec.android.app.fm': 'Radio',
    'com.sec.android.app.kidshome': 'Samsung Kids',
    'com.samsung.android.app.notes': 'Samsung Notes',
    'com.samsung.android.app.reminder': 'Reminder',
    'com.samsung.android.app.find': 'Samsung Find',
    'com.samsung.android.oneconnect': 'SmartThings',
    'com.samsung.android.app.watchmanager': 'Galaxy Wearable',
    'com.samsung.android.voc': 'Samsung Members',
    'com.samsung.android.game.gamehome': 'Gaming Hub',
    'com.sec.android.app.camera': 'Camera',
    'com.sec.android.gallery3d': 'Gallery',
    'com.sec.android.app.myfiles': 'My Files',
    'com.sec.android.app.sbrowser': 'Samsung Internet',
    'com.samsung.android.messaging': 'Samsung Messages',
    'com.samsung.android.dialer': 'Phone',
    'com.samsung.android.calendar': 'Samsung Calendar',
    'com.coloros.gallery3d': 'Gallery',
    'com.coloros.filemanager': 'File Manager',
}

SKIP_SEGMENTS = {'com', 'org', 'net', 'io', 'co', 'me', 'app', 'apps', 'android', 'mobile',
                 'client', 'google', 'sec', 'samsung', 'main', 'prod', 'release', 'lite', 'free'}


class InspectorError(RuntimeError):
    pass


# Set by governance.py: called with the package before any launch, raises InspectorError to refuse
launch_guard = None


def adb_shell(serial, *args, timeout=20):
    result = subprocess.run(['adb', '-s', serial, 'shell', *args],
                            capture_output=True, text=True, timeout=timeout)
    if result.returncode != 0:
        raise InspectorError(result.stderr.strip() or result.stdout.strip() or 'adb command failed')
    return result.stdout


def readable_name(package):
    """Returns (name, source) where source is "known" or "derived"."""
    if package in KNOWN_APPS:
        return KNOWN_APPS[package], 'known'
    segments = [s for s in package.split('.') if s.lower() not in SKIP_SEGMENTS]
    segment = segments[-1] if segments else package.split('.')[-1]
    words = re.sub(r'([a-z])([A-Z])', r'\1 \2', segment).replace('_', ' ').split()
    return ' '.join(w.capitalize() if w.islower() else w for w in words) or package, 'derived'


def validate_package(package):
    if not PACKAGE_RE.match(package or ''):
        raise InspectorError('Invalid package name')
    return package


def is_installed(serial, package):
    result = subprocess.run(['adb', '-s', serial, 'shell', 'pm', 'path', package],
                            capture_output=True, text=True, timeout=20)
    if 'package:' in result.stdout:
        return True
    if result.stderr.strip():
        # adb itself failed (phone unplugged or offline), which is not the same as "not installed"
        raise InspectorError(f'Phone not reachable: {result.stderr.strip()}')
    return False


def running_packages(serial):
    try:
        return {line.strip() for line in adb_shell(serial, 'ps', '-A', '-o', 'NAME').splitlines()}
    except Exception:
        return set()


def foreground_package(serial):
    try:
        out = adb_shell(serial, 'dumpsys', 'activity', 'activities')
        match = re.search(r'ResumedActivity: ActivityRecord\{[^}]+ ([A-Za-z0-9._]+)/', out)
        return match.group(1) if match else None
    except Exception:
        return None


def list_apps(serial, include_system=False):
    args = ['pm', 'list', 'packages'] + ([] if include_system else ['-3'])
    out = adb_shell(serial, *args)
    packages = sorted({line.split(':', 1)[1].strip() for line in out.splitlines() if line.startswith('package:')})
    running = running_packages(serial)
    foreground = foreground_package(serial)
    apps = []
    for package in packages:
        name, source = readable_name(package)
        apps.append({
            'package': package,
            'name': name,
            'name_source': source,
            'running': package in running,
            'foreground': package == foreground,
        })
    apps.sort(key=lambda a: a['name'].lower())
    return apps


def launch_app(serial, package):
    validate_package(package)
    if launch_guard is not None:
        launch_guard(package)
    if not is_installed(serial, package):
        raise InspectorError(f'{package} is not installed on this phone')
    out = adb_shell(serial, 'monkey', '-p', package, '-c', 'android.intent.category.LAUNCHER', '1')
    if 'No activities found' in out or 'Events injected: 1' not in out:
        raise InspectorError(f'{package} has no launcher screen to open')
    return True


def stop_app(serial, package):
    validate_package(package)
    if not is_installed(serial, package):
        raise InspectorError(f'{package} is not installed on this phone')
    adb_shell(serial, 'am', 'force-stop', package)
    return True


@inspector_bp.route('/api/device/<serial>/apps', methods=['GET'])
def api_list_apps(serial):
    include_system = request.args.get('all') in ('1', 'true', 'yes')
    try:
        apps = list_apps(serial, include_system)
        return jsonify({'success': True, 'serial': serial, 'count': len(apps),
                        'include_system': include_system, 'apps': apps})
    except subprocess.TimeoutExpired:
        return jsonify({'success': False, 'error': 'Phone did not answer in time'}), 504
    except InspectorError as e:
        return jsonify({'success': False, 'error': str(e)}), 502


def _app_action(serial, package, action, label):
    try:
        action(serial, package)
        name, _ = readable_name(package)
        return jsonify({'success': True, 'serial': serial, 'package': package, 'name': name, 'action': label})
    except subprocess.TimeoutExpired:
        return jsonify({'success': False, 'error': 'Phone did not answer in time'}), 504
    except InspectorError as e:
        code = (400 if 'Invalid package' in str(e) else 404 if 'not installed' in str(e)
                else 403 if 'allowed-apps' in str(e) else 502)
        return jsonify({'success': False, 'error': str(e)}), code


@inspector_bp.route('/api/device/<serial>/apps/<package>/launch', methods=['POST'])
def api_launch_app(serial, package):
    return _app_action(serial, package, launch_app, 'launch')


@inspector_bp.route('/api/device/<serial>/apps/<package>/stop', methods=['POST'])
def api_stop_app(serial, package):
    return _app_action(serial, package, stop_app, 'stop')
