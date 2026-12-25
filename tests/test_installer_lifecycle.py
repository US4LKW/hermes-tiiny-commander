"""Comprehensive automated tests for Hermes-Tiiny Universal Linux Installer & Portable Gateway."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.error
import urllib.request

RELEASE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RELEASE_ROOT))

from gateway.portable_gateway import GatewayRuntime, make_handler  # noqa: E402
from installer import engine, hermes_mgr, net_utils, tiiny_cli, web_ui  # noqa: E402


class MockTiinyDeviceHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def _send(self, code, obj):
        raw = json.dumps(obj).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):  # noqa: N802
        if self.path == '/api/v1/models':
            self._send(200, {'models': [
                {'model_id': 'Qwen/Qwen3.5-9B-Turbo', 'status': 'running', 'npu_usage': 24.0, 'type': 'chat'},
                {'model_id': 'orcarouter/Qwen4-35B-A3B-Uncensored', 'status': 'downloaded', 'npu_usage': 48.0, 'type': 'chat'},
                {'model_id': 'HiDream-ai/HiDream-O1-Image-Dev', 'status': 'downloaded', 'npu_usage': 23.0, 'type': 'image'},
                {'model_id': 'Qwen/Qwen-Image-2.1-PE-T2I', 'status': 'downloaded', 'npu_usage': 19.0, 'type': 'enhancer'},
            ]})
        elif self.path == '/api/v1/models/running':
            self._send(200, {'instances': {'running': [{'model_id': 'Qwen/Qwen3.5-9B-Turbo', 'active_request_count': 0}]}})
        elif self.path == '/v1/models':
            self._send(200, {'object': 'list', 'data': [
                {'id': 'Qwen/Qwen3.5-9B-Turbo', 'context_length': 262144, 'thinking': {'supported': True, 'toggleable': True}},
                {'id': 'orcarouter/Qwen4-35B-A3B-Uncensored', 'context_length': 262144, 'thinking': {'supported': True, 'toggleable': True, 'levels': ['low', 'high', 'xhigh']}},
            ]})
        else:
            self._send(404, {'error': 'not found'})

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get('Content-Length') or '0')
        _ = self.rfile.read(n)
        self._send(200, {'id': 'cmpl-1', 'choices': [{'message': {'role': 'assistant', 'content': 'ok'}}]})


class UniversalInstallerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix='hermes-tiiny-reltest-'))
        self.journal = engine.StateJournal(self.tmp / 'state.json')

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_01_net_utils_dual_urls_and_ipv4_validation(self) -> None:
        self.assertTrue(net_utils.is_valid_ipv4('192.168.10.50'))
        self.assertFalse(net_utils.is_valid_ipv4('not-an-ip'))
        self.assertFalse(net_utils.is_valid_ipv4('0.0.0.0'))
        self.assertFalse(net_utils.is_valid_ipv4('224.0.0.1'))
        urls = net_utils.build_service_urls(8787, path='/', query='token=abc')
        self.assertTrue(urls['hostname_url'].startswith('http://'))
        self.assertTrue(urls['ip_url'].startswith('http://'))
        self.assertIn(':8787/?token=abc', urls['hostname_url'])
        self.assertIn(':8787/?token=abc', urls['ip_url'])

    def test_02_portable_gateway_contracts_and_v4_receipts(self) -> None:
        dev_srv = ThreadingHTTPServer(('127.0.0.1', 0), MockTiinyDeviceHandler)
        dev_port = dev_srv.server_address[1]
        threading.Thread(target=dev_srv.serve_forever, daemon=True).start()

        rt = GatewayRuntime(
            device_url=f'http://127.0.0.1:{dev_port}',
            api_key='dev-key',
            client_keys={'client-secret-key'},
            state_dir=self.tmp / 'gw-state',
        )
        gw_srv = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(rt))
        gw_port = gw_srv.server_address[1]
        threading.Thread(target=gw_srv.serve_forever, daemon=True).start()
        try:
            base = f'http://127.0.0.1:{gw_port}'
            # /health open locally
            with urllib.request.urlopen(base + '/health', timeout=5) as r:
                h = json.loads(r.read().decode())
                self.assertTrue(h['ok'])
                self.assertEqual(h['version'], '0.8.4')

            # Unauthorized /catalog rejected with 401
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(base + '/catalog', timeout=5)
            self.assertEqual(ctx.exception.code, 401)

            hdrs = {'Authorization': 'Bearer client-secret-key'}
            req_cat = urllib.request.Request(base + '/catalog', headers=hdrs)
            with urllib.request.urlopen(req_cat, timeout=5) as r:
                cat = json.loads(r.read().decode())
                caps = cat['tiiny_capabilities']['models']
                self.assertIn('orcarouter/Qwen4-35B-A3B-Uncensored', caps)
                self.assertIn('image_generate', caps['HiDream-ai/HiDream-O1-Image-Dev']['routes'])
                self.assertIn('prompt_enhance', caps['Qwen/Qwen-Image-2.1-PE-T2I']['routes'])

            # Chat completion + v4 receipt lookup + ACK
            op_tok = 'v1.11111111111111111111111111111111'
            op_proof = 'p1.22222222222222222222222222222222'
            chat_hdrs = {
                **hdrs,
                'Content-Type': 'application/json',
                'X-Tiiny-Operation-Id': op_tok,
                'X-Tiiny-Operation-Proof': op_proof,
            }
            req_chat = urllib.request.Request(
                base + '/v1/chat/completions',
                data=json.dumps({'model': 'Qwen/Qwen3.5-9B-Turbo', 'messages': [{'role': 'user', 'content': 'hi'}]}).encode(),
                headers=chat_hdrs,
                method='POST',
            )
            with urllib.request.urlopen(req_chat, timeout=5) as r:
                self.assertEqual(r.status, 200)

            req_rcpt = urllib.request.Request(
                base + '/v1/tiiny/settlement-receipt',
                headers={**hdrs, 'X-Tiiny-Operation-Id': op_tok, 'X-Tiiny-Operation-Proof': op_proof},
            )
            with urllib.request.urlopen(req_rcpt, timeout=5) as r:
                ev = json.loads(r.read().decode())
                self.assertEqual(ev['status'], 'settled')
                rsha = ev['receipt_sha256']

            req_ack = urllib.request.Request(
                base + '/v1/tiiny/settlement-ack',
                data=b'',
                headers={**hdrs, 'X-Tiiny-Operation-Id': op_tok, 'X-Tiiny-Operation-Proof': op_proof, 'X-Tiiny-Receipt-SHA256': rsha},
                method='POST',
            )
            with urllib.request.urlopen(req_ack, timeout=5) as r:
                ack = json.loads(r.read().decode())
                self.assertTrue(ack['acknowledged'])
        finally:
            gw_srv.shutdown()
            gw_srv.server_close()
            dev_srv.shutdown()
            dev_srv.server_close()

    def test_03_install_commit_and_mid_interrupt_repair_lifecycle(self) -> None:
        steps_seen = []
        logs = []

        # 1. Simulate Ctrl+C mid-install (at plugins step)
        with (
            mock.patch.object(hermes_mgr, 'ensure_hermes_installed_and_updated', return_value={'binary': '/fake/hermes', 'version': '1.0.6'}),
            mock.patch.object(hermes_mgr, 'ensure_hermes_webapp_and_dashboard', return_value={'hermes-gateway.service': 'active'}),
            mock.patch.object(hermes_mgr, 'ensure_tiiny_gateway', return_value={'action': 'installed', 'health': {'ok': True}}),
            mock.patch.object(tiiny_cli, 'fetch_tiiny_api_key', return_value='k'),
            mock.patch.object(hermes_mgr, 'install_plugins_atomic', side_effect=KeyboardInterrupt()),
        ):
            with self.assertRaises(KeyboardInterrupt):
                engine.execute_install_pipeline(
                    release_root=RELEASE_ROOT,
                    journal=self.journal,
                    mode='install',
                    device_ip='192.168.10.50',
                    tiiny_binary='/fake/tiiny',
                    log=logs.append,
                    on_step=lambda a, b, c: steps_seen.append((a, b)),
                )

        st_mid = self.journal.load()
        self.assertEqual(st_mid.status, 'INTERRUPTED')
        self.assertEqual(st_mid.current_step, 'plugins')

        # inspect_host must recommend 'repair' after interruption!
        snap = engine.inspect_host(self.journal)
        self.assertEqual(snap['recommended_mode'], 'repair')

        # 2. Now run repair -> reaches COMMITTED_COMPLETE
        with (
            mock.patch.object(hermes_mgr, 'ensure_hermes_installed_and_updated', return_value={'binary': '/fake/hermes', 'version': '1.0.6'}),
            mock.patch.object(hermes_mgr, 'ensure_hermes_webapp_and_dashboard', return_value={'hermes-gateway.service': 'active'}),
            mock.patch.object(hermes_mgr, 'ensure_tiiny_gateway', return_value={'action': 'installed', 'health': {'ok': True}}),
            mock.patch.object(tiiny_cli, 'fetch_tiiny_api_key', return_value='k'),
            mock.patch.object(hermes_mgr, 'install_plugins_atomic', return_value={'tiiny-integration': {'validate_ok': True}}),
            mock.patch.object(hermes_mgr, 'configure_hermes_for_tiiny', return_value={'sync': {'status': 'CLEAN'}}),
            mock.patch.object(hermes_mgr, 'restart_and_verify_stack', return_value={'hermes_git_clean': True}),
        ):
            res = engine.execute_install_pipeline(
                release_root=RELEASE_ROOT,
                journal=self.journal,
                mode='repair',
                device_ip='192.168.10.50',
                tiiny_binary='/fake/tiiny',
                log=logs.append,
                on_step=lambda a, b, c: steps_seen.append((a, b)),
            )

        self.assertTrue(res['ok'])
        self.assertEqual(self.journal.load().status, 'COMMITTED_COMPLETE')
        # Reference card MUST include WebApp URL, Tiiny Lab URL, and `hermes update` warning!
        card_txt = res['reference_card']['text']
        self.assertIn(':9120', card_txt)
        self.assertIn(':9120/tiiny', card_txt)
        self.assertIn('hermes update', card_txt)
        self.assertIn('Do NOT click "Try again"', card_txt)

    def test_04_stage2_5_model_preview_and_web_ui_token_auth(self) -> None:
        # Test Stage 2.5 preview normalization (including Qwen4 auto_optimization badge)
        dev_srv = ThreadingHTTPServer(('127.0.0.1', 0), MockTiinyDeviceHandler)
        dev_port = dev_srv.server_address[1]
        threading.Thread(target=dev_srv.serve_forever, daemon=True).start()
        try:
            inv = tiiny_cli.fetch_device_models(gateway_url=f'http://127.0.0.1:{dev_port}')
            # Direct /api/v1/models check
            with urllib.request.urlopen(f'http://127.0.0.1:{dev_port}/api/v1/models', timeout=5) as r:
                raw = json.loads(r.read().decode())
            norm = tiiny_cli._normalize_preview_models(raw, source='mock')
            self.assertEqual(norm['total_count'], 4)
            self.assertEqual(len(norm['chat_models']), 2)
            self.assertEqual(len(norm['image_models']), 1)
            self.assertEqual(len(norm['enhancer_models']), 1)
            q4 = [m for m in norm['chat_models'] if 'Qwen4' in m['model_id']][0]
            self.assertIn('Anti-loop', q4['auto_optimization'])

            # Test Web Installer HTTP Server token security + endpoints
            sess = web_ui.WebInstallerSession(RELEASE_ROOT, self.journal)
            wsrv = ThreadingHTTPServer(('127.0.0.1', 0), web_ui.make_web_handler(sess))
            wport = wsrv.server_address[1]
            threading.Thread(target=wsrv.serve_forever, daemon=True).start()
            try:
                # Bad token -> 403
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(f'http://127.0.0.1:{wport}/?token=wrong', timeout=5)
                self.assertEqual(ctx.exception.code, 403)

                # Valid token -> 200 HTML
                with urllib.request.urlopen(f'http://127.0.0.1:{wport}/?token={sess.token}', timeout=5) as r:
                    html = r.read().decode('utf-8')
                    self.assertEqual(r.status, 200)
                    self.assertIn('TiinyOS &rarr; Settings &rarr; Network', html)
                    self.assertIn('Finish &amp; Stop Installer', html)
                    self.assertIn('hermes update', html)

                # /api/finish sets stop_event cleanly
                req_fin = urllib.request.Request(
                    f'http://127.0.0.1:{wport}/api/finish?token={sess.token}',
                    data=json.dumps({'message': 'Done!'}).encode(),
                    headers={'Content-Type': 'application/json'},
                    method='POST',
                )
                with urllib.request.urlopen(req_fin, timeout=5) as r:
                    self.assertEqual(r.status, 200)
                self.assertTrue(sess.stop_event.wait(timeout=2.0))
            finally:
                wsrv.shutdown()
                wsrv.server_close()
        finally:
            dev_srv.shutdown()
            dev_srv.server_close()

    def test_05_release_hygiene_zero_cyrillic_zero_private_leaks_and_syntax(self) -> None:
        cyrillic_re = re.compile(r'[\u0400-\u04FF]')
        forbidden_tokens = ('trade.local', 'btcadmin', '/home/hermes', '192.168.10.66', '192.168.10.152', 'hermes-project')
        bad_cyrillic = []
        bad_private = []
        py_files = []

        for p in sorted(RELEASE_ROOT.rglob('*')):
            if not p.is_file() or '__pycache__' in p.parts or '.git' in p.parts:
                continue
            if p.suffix.lower() in ('.jpg', '.jpeg', '.png', '.webp', '.gif', '.ico'):
                continue
            rel = p.relative_to(RELEASE_ROOT).as_posix()
            if rel == 'tests/test_installer_lifecycle.py':
                py_files.append(p)
                continue
            text = p.read_text(encoding='utf-8', errors='ignore')
            if cyrillic_re.search(text):
                bad_cyrillic.append(rel)
            for tok in forbidden_tokens:
                if tok in text:
                    bad_private.append(f'{rel}:{tok}')
            if p.suffix == '.py':
                py_files.append(p)

        self.assertEqual(bad_cyrillic, [], f'Cyrillic found in release/: {bad_cyrillic}')
        self.assertEqual(bad_private, [], f'Private host references found in release/: {bad_private}')

        # Verify bash syntax of install.sh
        sh = RELEASE_ROOT / 'install.sh'
        self.assertTrue(os.access(sh, os.X_OK), 'release/install.sh must be executable')
        subprocess.run(['bash', '-n', str(sh)], check=True)

        # Verify Python syntax of every .py file in release/
        subprocess.run([sys.executable, '-m', 'py_compile', *[str(f) for f in py_files]], check=True)

    def test_06_dual_uninstall_scopes_always_preserve_tiiny_cli(self) -> None:
        fake_home = self.tmp / 'fake-home'
        fake_hermes = fake_home / '.hermes'
        (fake_hermes / 'plugins/tiiny-integration').mkdir(parents=True)
        (fake_hermes / 'plugins/image_gen/tiiny').mkdir(parents=True)
        (fake_hermes / 'tiiny-gateway-portable').mkdir(parents=True)
        (fake_hermes / 'hermes-agent').mkdir(parents=True)
        (fake_hermes / 'sessions').mkdir(parents=True)
        (fake_hermes / 'sessions/chat1.json').write_text('{}', encoding='utf-8')
        (fake_hermes / 'tiiny-model-profiles.json').write_text('{"schema":1,"models":{}}', encoding='utf-8')
        (fake_home / '.local/bin').mkdir(parents=True)
        (fake_home / '.local/bin/hermes').write_text('#!/bin/sh\n', encoding='utf-8')
        # Official Tiiny CLI & auth profile MUST NEVER be deleted!
        (fake_home / '.local/bin/tiiny').write_text('#!/bin/sh\n', encoding='utf-8')
        (fake_home / '.tiiny').mkdir(parents=True)
        (fake_home / '.tiiny/profile.json').write_text('{"ready":true}', encoding='utf-8')

        logs: list[str] = []
        with (
            mock.patch.object(Path, 'home', return_value=fake_home),
            mock.patch.dict(os.environ, {'HERMES_HOME': str(fake_hermes)}),
            mock.patch.object(hermes_mgr, '_systemctl_user', return_value=(0, '', '')),
        ):
            # 1. Integration-only uninstall preserves Hermes + sessions + profiles + Tiiny CLI
            r1 = engine.execute_install_pipeline(
                release_root=RELEASE_ROOT,
                journal=self.journal,
                mode='uninstall',
                device_ip=None,
                tiiny_binary=str(fake_home / '.local/bin/tiiny'),
                log=logs.append,
                on_step=lambda *_a: None,
                remove_profiles_on_uninstall=False,
                uninstall_scope='integration_only',
            )
            self.assertTrue(r1['ok'])
            self.assertFalse((fake_hermes / 'plugins/tiiny-integration').exists())
            self.assertFalse((fake_hermes / 'plugins/image_gen/tiiny').exists())
            self.assertFalse((fake_hermes / 'tiiny-gateway-portable').exists())
            self.assertTrue((fake_hermes / 'hermes-agent').exists())
            self.assertTrue((fake_hermes / 'sessions/chat1.json').exists())
            self.assertTrue((fake_hermes / 'tiiny-model-profiles.json').exists())
            self.assertTrue((fake_home / '.local/bin/hermes').exists())
            self.assertTrue((fake_home / '.local/bin/tiiny').exists())
            self.assertTrue((fake_home / '.tiiny/profile.json').exists())

            # 2. Full removal deletes Hermes + ~/.hermes + hermes launcher, NEVER touches Official Tiiny CLI!
            r2 = engine.execute_install_pipeline(
                release_root=RELEASE_ROOT,
                journal=self.journal,
                mode='uninstall',
                device_ip=None,
                tiiny_binary=str(fake_home / '.local/bin/tiiny'),
                log=logs.append,
                on_step=lambda *_a: None,
                uninstall_scope='full_with_hermes',
            )
            self.assertTrue(r2['ok'])
            self.assertEqual(r2['uninstall_scope'], 'full_with_hermes')
            self.assertFalse(fake_hermes.exists())
            self.assertFalse((fake_home / '.local/bin/hermes').exists())
            # Official Tiiny CLI MUST STILL EXIST UNTOUCHED!
            self.assertTrue((fake_home / '.local/bin/tiiny').is_file())
            self.assertTrue((fake_home / '.tiiny/profile.json').is_file())

    def test_07_real_tiiny_cli_status_version_and_api_key_parsers(self) -> None:
        real_status_out = (
            'Device: fe80::1234:5678:9abc:def0%eth0\n'
            'Serial number: TNYM00000000000000X\n'
            'Connected: True\n'
            'Activated: True\n'
            'Service version: 0.1.62\n'
        )
        real_auth_info = 'Username: alice\nEmail: alice@example.com\n'
        real_auth_key = (
            'API Credentials: tiiny_test_1234567890abcdef123456\n'
            'openai: http://openai.api.tiiny/v1\n'
            'anthropic: http://anthropic.api.tiiny\n'
        )

        def fake_run(argv, **_kw):
            if argv[1:] == ['cli', 'version']:
                return 0, 'tiiny-cli-linux-amd64-v0.0.11\n', ''
            if argv[1:] == ['status']:
                return 0, real_status_out, ''
            if argv[1:] == ['auth', 'info']:
                return 0, real_auth_info, ''
            if argv[1:] == ['auth', 'key']:
                return 0, real_auth_key, ''
            raise AssertionError(f'Unexpected command: {argv}')

        with mock.patch.object(tiiny_cli, '_run_cmd', side_effect=fake_run):
            self.assertEqual(tiiny_cli.get_tiiny_version('/fake/tiiny'), '0.0.11')
            st = tiiny_cli.get_tiiny_status('/fake/tiiny')
            self.assertTrue(st['ready'])
            self.assertTrue(st['connected'])
            self.assertTrue(st['authenticated'])
            self.assertEqual(st['username'], 'alice')
            with mock.patch.object(Path, 'home', return_value=self.tmp / 'empty-home'):
                key = tiiny_cli.fetch_tiiny_api_key('/fake/tiiny')
                self.assertEqual(key, 'tiiny_test_1234567890abcdef123456')

        # Verify real Tiiny /api/v1/models schema classification (Text-to-Image, Text-to-Video, 3D, Chat, PE)
        sample_api_payload = {
            'object': 'list',
            'data': [
                {'model_id': 'orcarouter/Qwen4-35B-A3B-Uncensored', 'status': 'downloaded', 'type': 'Image-Text-to-Text', 'capabilities': ['main'], 'output': 'Text', 'npu_usage': 48},
                {'model_id': 'black-forest-labs/flux-3-image-klein', 'status': 'downloaded', 'type': 'Text-to-Image', 'capabilities': ['image'], 'output': 'Image', 'npu_usage': 22},
                {'model_id': 'lightx2v/MiniMax-H3-Turbo', 'status': 'downloaded', 'type': 'Text-to-Video', 'capabilities': ['Video'], 'output': 'Video', 'npu_usage': 28},
                {'model_id': 'TencentARC/Pixal3D', 'status': 'downloaded', 'type': 'Image-to-3D', 'capabilities': ['Image', '3d'], 'output': '3D', 'npu_usage': 24},
                {'model_id': 'Qwen/Qwen-Image-2.1-PE-T2I', 'status': 'downloaded', 'type': 'Text Generation', 'capabilities': ['main'], 'output': 'Text', 'npu_usage': 19},
            ],
        }
        norm = tiiny_cli._normalize_preview_models(sample_api_payload, source='http://tiinyhost.local/api/v1/models')
        self.assertEqual([m['model_id'] for m in norm['chat_models']], ['orcarouter/Qwen4-35B-A3B-Uncensored'])
        self.assertEqual([m['model_id'] for m in norm['image_models']], ['black-forest-labs/flux-3-image-klein'])
        self.assertEqual([m['model_id'] for m in norm['enhancer_models']], ['Qwen/Qwen-Image-2.1-PE-T2I'])
        self.assertEqual(
            sorted(m['model_id'] for m in norm['other_models']),
            ['TencentARC/Pixal3D', 'lightx2v/MiniMax-H3-Turbo'],
        )
        self.assertIn('Anti-loop', norm['chat_models'][0]['auto_optimization'] or '')

    def test_08_web_installer_sigint_double_tap_and_osc8_links(self) -> None:
        # First Ctrl+C (accidental copy attempt) must NOT stop the installer; second within 3s MUST stop it
        guard = web_ui.SigintDoubleTapGuard(window_seconds=3.0)
        self.assertFalse(guard.register_press(now=100.0))
        self.assertFalse(guard.register_press(now=105.0))  # outside 3s window -> still guarded
        self.assertTrue(guard.register_press(now=106.5))   # within 3s window -> confirmed stop
        self.assertFalse(guard.register_press(now=107.0))  # reset after confirmation

        # OSC 8 hyperlink wrapping when TTY vs plain text when non-TTY
        url = 'http://192.168.1.50:8787/?token=abc123'
        self.assertEqual(web_ui._osc8_link(url, is_tty=False), url)
        tty_link = web_ui._osc8_link(url, is_tty=True)
        self.assertTrue(tty_link.startswith(f'\033]8;;{url}\033\\'))
        self.assertIn(url, tty_link)
        self.assertTrue(tty_link.endswith('\033]8;;\033\\'))

    def test_09_state_aware_available_actions_all_states(self) -> None:
        # 1. Clean machine -> ONLY Install enabled; Update, Repair, Uninstall disabled
        fresh = engine.compute_available_actions(
            hermes_installed=False,
            plugin_tiiny_integration=False,
            plugin_image_gen_tiiny=False,
            gateway_installed=False,
            previous_status='IDLE',
        )
        self.assertTrue(fresh['install']['enabled'])
        self.assertFalse(fresh['update']['enabled'])
        self.assertFalse(fresh['repair']['enabled'])
        self.assertFalse(fresh['uninstall']['enabled'])

        # 2. Fully installed -> Install disabled; Update, Repair, Uninstall enabled
        installed = engine.compute_available_actions(
            hermes_installed=True,
            plugin_tiiny_integration=True,
            plugin_image_gen_tiiny=True,
            gateway_installed=True,
            previous_status='COMMITTED_COMPLETE',
        )
        self.assertFalse(installed['install']['enabled'])
        self.assertTrue(installed['update']['enabled'])
        self.assertTrue(installed['repair']['enabled'])
        self.assertTrue(installed['uninstall']['enabled'])
        self.assertTrue(installed['uninstall']['integration_only_enabled'])

        # 3. Interrupted mid-run -> Repair & Uninstall enabled; Install & Update disabled
        interrupted = engine.compute_available_actions(
            hermes_installed=True,
            plugin_tiiny_integration=False,
            plugin_image_gen_tiiny=False,
            gateway_installed=False,
            previous_status='INTERRUPTED',
        )
        self.assertFalse(interrupted['install']['enabled'])
        self.assertFalse(interrupted['update']['enabled'])
        self.assertTrue(interrupted['repair']['enabled'])
        self.assertTrue(interrupted['uninstall']['enabled'])

        # 4. Hermes only (no Tiiny add-on yet) -> Install Tiiny Add-on + Repair + Full Uninstall enabled; Update & Integration-only Uninstall disabled
        hermes_only = engine.compute_available_actions(
            hermes_installed=True,
            plugin_tiiny_integration=False,
            plugin_image_gen_tiiny=False,
            gateway_installed=False,
            previous_status='IDLE',
        )
        self.assertTrue(hermes_only['install']['enabled'])
        self.assertIn('Hermes Detected', hermes_only['install']['label'])
        self.assertFalse(hermes_only['update']['enabled'])
        self.assertTrue(hermes_only['uninstall']['enabled'])
        self.assertFalse(hermes_only['uninstall']['integration_only_enabled'])
        self.assertTrue(hermes_only['uninstall']['full_with_hermes_enabled'])

    def test_10_reference_card_docker_hints_and_fallback_dashboard_unit(self) -> None:
        # Reference card omits Docker hint when Docker is ready, includes clear hint when missing/denied
        card_ready = engine.build_reference_card(linger_enabled=True, docker_info={'status': 'ready'})
        self.assertNotIn('get.docker.com', card_ready['text'])
        card_missing = engine.build_reference_card(linger_enabled=True, docker_info={'status': 'not_installed'})
        self.assertIn('get.docker.com', card_missing['text'])
        card_denied = engine.build_reference_card(linger_enabled=True, docker_info={'status': 'permission_denied'})
        self.assertIn('usermod -aG docker', card_denied['text'])

        # Fallback dashboard unit creation: default 127.0.0.1 and explicit 0.0.0.0 LAN overwrite
        fake_home = self.tmp / 'dash-home'
        fake_home.mkdir()
        logs: list[str] = []
        with mock.patch.object(Path, 'home', return_value=fake_home), \
             mock.patch.object(hermes_mgr, 'hermes_home', return_value=fake_home / '.hermes'), \
             mock.patch.object(hermes_mgr, '_run', return_value=(0, 'usage: hermes dashboard [--host HOST] [--port PORT] [--no-open]', '')):
            hermes_mgr._ensure_fallback_dashboard_unit('/fake/hermes', logs.append)
            unit = fake_home / '.config/systemd/user/hermes-dashboard.service'
            self.assertTrue(unit.is_file())
            self.assertIn('ExecStart=/fake/hermes dashboard --host 127.0.0.1 --port 9119 --no-open', unit.read_text(encoding='utf-8'))

            hermes_mgr._ensure_fallback_dashboard_unit('/fake/hermes', logs.append, bind_host='0.0.0.0', overwrite_existing=True)
            self.assertIn('ExecStart=/fake/hermes dashboard --host 0.0.0.0 --port 9119 --no-open', unit.read_text(encoding='utf-8'))

    def test_11_console_ui_state_guards_and_strict_menu_validation(self) -> None:
        from installer import console_ui

        # 1. Preset --mode uninstall on a clean machine must be refused cleanly (rc=2), NEVER mutate
        fresh_snap = {
            'previous_state': {'status': 'IDLE'},
            'recommended_mode': 'install',
            'available_actions': engine.compute_available_actions(
                hermes_installed=False,
                plugin_tiiny_integration=False,
                plugin_image_gen_tiiny=False,
                gateway_installed=False,
                previous_status='IDLE',
            ),
            'os_tools': {'docker': True, 'docker_info': {'label': 'Ready'}, 'systemd_user_ready': True},
            'tiiny_cli': {'installed': True, 'binary': '/fake/tiiny', 'version': '0.0.11', 'ready': True, 'device_ip': None},
            'hermes': {'installed': False, 'version': None},
            'integration': {'tiiny_gateway_active': False, 'tiiny_gateway_installed': False, 'plugin_tiiny_integration': False, 'plugin_image_gen_tiiny': False},
        }
        with mock.patch.object(engine, 'inspect_host', return_value=fresh_snap):
            rc_u = console_ui.run_console_wizard(RELEASE_ROOT, self.journal, preset_mode='uninstall', non_interactive=True)
            self.assertEqual(rc_u, 2)
            rc_up = console_ui.run_console_wizard(RELEASE_ROOT, self.journal, preset_mode='update', non_interactive=True)
            self.assertEqual(rc_up, 2)

        # 2. _ask_choice rejects typos and treats 'q' as 'quit' (never silently executes option 1)
        inputs = iter(['9', 'abc', 'q'])
        with mock.patch('builtins.input', side_effect=lambda _p='': next(inputs)):
            self.assertEqual(console_ui._ask_choice('Pick', ['1', '2'], default='1'), 'quit')

        # 3. Non-interactive uninstall when only Hermes exists (no Tiiny integration) must refuse cleanly (rc=2)
        hermes_only_snap = dict(fresh_snap)
        hermes_only_snap['hermes'] = {'installed': True, 'version': '1.0.6'}
        hermes_only_snap['available_actions'] = engine.compute_available_actions(
            hermes_installed=True,
            plugin_tiiny_integration=False,
            plugin_image_gen_tiiny=False,
            gateway_installed=False,
            previous_status='IDLE',
        )
        with mock.patch.object(engine, 'inspect_host', return_value=hermes_only_snap):
            rc_ni = console_ui.run_console_wizard(RELEASE_ROOT, self.journal, preset_mode='uninstall', non_interactive=True)
            self.assertEqual(rc_ni, 2)

    def test_12_docker_sandbox_awareness_and_safe_cleanup(self) -> None:
        from installer import docker_mgr

        # 1. Hermes dynamic prompt_section MUST honestly reflect Docker availability (zero false belief!)
        sys.path.insert(0, str(RELEASE_ROOT / 'plugins'))
        try:
            import importlib
            ps = importlib.import_module('tiiny-integration.prompt_section')
        finally:
            if str(RELEASE_ROOT / 'plugins') in sys.path:
                sys.path.remove(str(RELEASE_ROOT / 'plugins'))

        fake_st = {
            'ok': True,
            'residency_mode': 'multi_fit',
            'resident_models': ['Qwen/Qwen3.5-9B-Turbo'],
            'gateway_health': {'version': '0.8.4', 'phase': 'idle', 'resident_allocated_percent': 24, 'npu_limit_percent': 95, 'available_headroom_percent': 71},
        }
        fake_ml = {'ok': True, 'models': [{'model_id': 'Qwen/Qwen3.5-9B-Turbo', 'routes': ['text', 'tool_use'], 'npu_usage': 24, 'resident': True}]}

        txt_no_docker = ps.build_tiiny_prompt_section(status_fn=lambda: fake_st, models_fn=lambda: fake_ml, docker_ready=False)
        self.assertIn('Docker sandbox is NOT installed', txt_no_docker)
        self.assertIn('Do NOT assume or claim Docker container sandboxing is available', txt_no_docker)

        txt_with_docker = ps.build_tiiny_prompt_section(status_fn=lambda: fake_st, models_fn=lambda: fake_ml, docker_ready=True)
        self.assertIn('Isolated Docker sandbox is AVAILABLE', txt_with_docker)
        self.assertIn('-u $(id -u):$(id -g)', txt_with_docker)
        self.assertIn('PYTHONDONTWRITEBYTECODE=1', txt_with_docker)
        self.assertLessEqual(len(txt_with_docker), 3100)

        # 2. docker_mgr counts sandbox vs other containers accurately and never deletes user's containers
        def fake_quiet(argv, **_kw):
            if argv == ['docker', 'info']:
                return 0, 'Server Version: 27.0', ''
            if argv[:3] == ['docker', 'images', '-q']:
                return 0, 'abc123\n', ''
            if argv[:3] == ['docker', 'ps', '-a']:
                return 0, 'my-postgres\nhermes-tiiny-sandbox-1\nmy-redis\n', ''
            if argv[:3] == ['docker', 'ps', '-aq']:
                return 0, 'cid_sandbox_1\n', ''
            if argv[:3] == ['docker', 'rm', '-f']:
                return 0, argv[3], ''
            if argv[:2] == ['docker', 'rmi']:
                return 0, 'Untagged', ''
            raise AssertionError(f'Unexpected docker call: {argv}')

        with mock.patch.object(docker_mgr.shutil, 'which', return_value='/usr/bin/docker'), \
             mock.patch.object(docker_mgr, '_quiet_run', side_effect=fake_quiet):
            st = docker_mgr.check_docker_status()
            self.assertEqual(st['status'], 'ready')
            self.assertEqual(st['sandbox_containers_count'], 1)
            self.assertEqual(st['other_containers_count'], 2)
            logs: list[str] = []
            res = docker_mgr.cleanup_sandbox_artifacts(self.journal, logs.append, remove_image=True)
            self.assertEqual(res['removed_containers'], ['cid_sandbox_1'])
            self.assertTrue(res['removed_image'])

        # 3. Web UI contains explicit terminal sudo notice & REMOVE DOCKER double-confirmation guard
        self.assertIn('sudo</code> password safely inside the terminal', web_ui._INDEX_HTML)
        self.assertIn('REMOVE DOCKER', web_ui._INDEX_HTML)
        self.assertIn('/api/docker/install', web_ui._INDEX_HTML)

    def test_13_unactivated_device_gate_and_zero_browser_passwords(self) -> None:
        from installer import console_ui

        # 1. Zero password inputs anywhere in Web Installer HTML (all credentials entered strictly in /dev/tty)
        self.assertNotIn('type="password"', web_ui._INDEX_HTML)
        self.assertIn('id="inspect-loading"', web_ui._INDEX_HTML)
        self.assertIn('class="btn-row hidden" id="mode-buttons"', web_ui._INDEX_HTML)
        self.assertIn('if (!STATE.snap) return;', web_ui._INDEX_HTML)
        self.assertIn('tiiny-unactivated-box', web_ui._INDEX_HTML)
        self.assertIn('tiiny init', web_ui._INDEX_HTML)
        self.assertIn('/api/tiiny/login/job', web_ui._INDEX_HTML)

        # 2. `Activated: False` forces ready=False and aborts login_tiiny_in_tty + Console Stage 2 cleanly
        unactivated_out = (
            'Device: 192.168.1.50\n'
            'Connected: True\n'
            'Activated: False\n'
        )
        def fake_run(argv, **_kw):
            if argv[1:] == ['status']:
                return 0, unactivated_out, ''
            if argv[1:] == ['auth', 'info']:
                return 1, '', 'not logged in'
            if argv[1:] == ['cli', 'check']:
                return 0, 'up to date', ''
            if argv[1:] == ['cli', 'version']:
                return 0, 'v0.0.11', ''
            raise AssertionError(f'Unexpected command: {argv}')

        with mock.patch.object(tiiny_cli, '_run_cmd', side_effect=fake_run):
            st = tiiny_cli.get_tiiny_status('/fake/tiiny')
            self.assertTrue(st['connected'])
            self.assertIs(st['activated'], False)
            self.assertFalse(st['ready'])

            ok_l, msg_l, st_l = tiiny_cli.login_tiiny_in_tty('/fake/tiiny', lambda _m: None)
            self.assertFalse(ok_l)
            self.assertEqual(msg_l, 'DEVICE_NOT_ACTIVATED')
            self.assertIs(st_l['activated'], False)

            fake_snap = {'tiiny_cli': {'binary': '/fake/tiiny', 'version': '0.0.11'}}
            b_out, ip_out = console_ui._stage2_tiiny_cli_gate(fake_snap, non_interactive=False)
            self.assertIsNone(b_out)
            self.assertIsNone(ip_out)

    def test_14_streaming_output_ansi_strip_and_scrollable_progress_ui(self) -> None:
        # 1. _run_streaming streams lines live and strips ANSI escape codes
        lines: list[str] = []
        rc, out = hermes_mgr._run_streaming(
            [sys.executable, '-c', 'print("\\x1b[32mline one\\x1b[0m", flush=True); print("line two", flush=True)'],
            lines.append,
            prefix='demo',
            timeout_s=15.0,
        )
        self.assertEqual(rc, 0)
        self.assertIn('line one', out)
        self.assertTrue(any('[demo] line one' in ln for ln in lines))
        self.assertTrue(any('[demo] line two' in ln for ln in lines))
        self.assertFalse(any('\x1b' in ln for ln in lines))

        # 2. Web UI has scrollable models viewport + animated progress bar + elapsed timer + real Cancel button
        self.assertIn('class="models-scroll"', web_ui._INDEX_HTML)
        self.assertIn('id="progress-bar"', web_ui._INDEX_HTML)
        self.assertIn('id="progress-elapsed"', web_ui._INDEX_HTML)
        self.assertIn('id="progress-banner"', web_ui._INDEX_HTML)
        self.assertIn('id="btn-cancel-job"', web_ui._INDEX_HTML)
        self.assertIn('/api/cancel', web_ui._INDEX_HTML)
        self.assertIn('class="refbox"', web_ui._INDEX_HTML)
        self.assertIn('document.execCommand("copy")', web_ui._INDEX_HTML)
        self.assertIn('copyReferenceAndLog()', web_ui._INDEX_HTML)
        self.assertIn('copyInstallLog()', web_ui._INDEX_HTML)
        self.assertIn('Installer Stopped Cleanly — Your Services Are Running', web_ui._INDEX_HTML)

        # 3. Real cancellation interrupts a running streaming subprocess promptly
        hermes_mgr.reset_cancel()
        def trigger_cancel():
            time.sleep(0.3)
            hermes_mgr.request_cancel()
        t = threading.Thread(target=trigger_cancel, daemon=True)
        t.start()
        with self.assertRaises(KeyboardInterrupt):
            hermes_mgr._run_streaming([sys.executable, '-c', 'import time; time.sleep(30)'], lambda _m: None, timeout_s=10.0)
        hermes_mgr.reset_cancel()

        # 4. install.sh must NOT use `exec` so bash EXIT trap always deletes /tmp/hermes-tiiny-release.*
        sh_src = (RELEASE_ROOT / 'install.sh').read_text(encoding='utf-8')
        self.assertIn("trap 'rm -rf \"$CLEANUP_DIR\"' EXIT", sh_src)
        self.assertNotIn('exec env PYTHONPATH=', sh_src)

        # 5. tiiny-integration config_sync fallback YAML parser works with zero PyYAML dependency
        sys.path.insert(0, str(RELEASE_ROOT / 'plugins'))
        try:
            import importlib
            cs = importlib.import_module('tiiny-integration.core.config_sync')
        finally:
            if str(RELEASE_ROOT / 'plugins') in sys.path:
                sys.path.remove(str(RELEASE_ROOT / 'plugins'))
        sample_yaml = (
            'model:\n'
            '  provider: custom\n'
            '  base_url: http://127.0.0.1:8767/v1\n'
            '  default: Qwen/Qwen3.6-35B-A3B-Turbo\n'
            'delegation:\n'
            '  backends:\n'
            '    model_map:\n'
            '      options:\n'
            '        - name: coding\n'
            '          base_url: http://127.0.0.1:8767/v1\n'
            '          model: Qwen/Qwen3-Coder-Next\n'
        )
        parsed = cs._fallback_parse_tiiny_config_yaml(sample_yaml)
        self.assertEqual(parsed['model']['default'], 'Qwen/Qwen3.6-35B-A3B-Turbo')
        self.assertEqual(parsed['delegation']['backends']['model_map']['options'][0]['model'], 'Qwen/Qwen3-Coder-Next')

    def test_15_web_access_modes_and_terminal_auth_bridge(self) -> None:
        from installer import console_ui

        # 1. Browser auth detection (none -> basic_auth scrypt -> oauth client_id)
        fake_hhome = self.tmp / 'auth-hermes'
        fake_hhome.mkdir()
        self.assertFalse(hermes_mgr.is_hermes_browser_auth_configured(fake_hhome))
        (fake_hhome / 'config.yaml').write_text('dashboard:\n  basic_auth:\n    password_hash: "scrypt$16384$8$1$abc$def"\n', encoding='utf-8')
        self.assertTrue(hermes_mgr.is_hermes_browser_auth_configured(fake_hhome))
        (fake_hhome / 'config.yaml').write_text('dashboard:\n  oauth:\n    client_id: "agent:test123"\n', encoding='utf-8')
        self.assertTrue(hermes_mgr.is_hermes_browser_auth_configured(fake_hhome))

        # 2. _remove_env_keys strips leftover HERMES_DASHBOARD_SESSION_TOKEN without touching other secrets
        env_file = fake_hhome / '.env'
        env_file.write_text('TIINY_CONTEXT_CHAT_API_KEY=keep-me\nHERMES_DASHBOARD_SESSION_TOKEN=dead-token\n', encoding='utf-8')
        hermes_mgr._remove_env_keys(env_file, {'HERMES_DASHBOARD_SESSION_TOKEN'})
        env_after = env_file.read_text(encoding='utf-8')
        self.assertIn('TIINY_CONTEXT_CHAT_API_KEY=keep-me', env_after)
        self.assertNotIn('HERMES_DASHBOARD_SESSION_TOKEN', env_after)

        # 3. Reference card reflects local_no_password (127.0.0.1 + SSH tip) vs lan_with_password (LAN URLs)
        card_local = engine.build_reference_card(linger_enabled=True, docker_info={'status': 'ready'}, web_access_mode='local_no_password')
        self.assertTrue(card_local['local_only'])
        self.assertEqual(card_local['webapp']['hostname_url'], 'http://127.0.0.1:9120')
        self.assertEqual(card_local['tiiny_lab']['hostname_url'], 'http://127.0.0.1:9120/tiiny')
        self.assertIn('ssh -L 9120:127.0.0.1:9120', card_local['text'])

        card_lan = engine.build_reference_card(linger_enabled=True, docker_info={'status': 'ready'}, web_access_mode='lan_with_password')
        self.assertFalse(card_lan['local_only'])
        self.assertNotIn('127.0.0.1:9120', card_lan['webapp']['hostname_url'])
        self.assertIn('hermes dashboard password', card_lan['text'])

        # 4. Console Stage 2.6 preserves existing auth automatically without prompting; asks 3 options when fresh
        self.assertEqual(console_ui._stage2_6_web_access_gate({'hermes': {'browser_auth_configured': True}}), 'preserve')
        self.assertEqual(console_ui._stage2_6_web_access_gate({'hermes': {'browser_auth_configured': False}}, non_interactive=True), 'local_no_password')
        with mock.patch('builtins.input', return_value='1'):
            self.assertEqual(console_ui._stage2_6_web_access_gate({'hermes': {'browser_auth_configured': False}}), 'lan_with_password')
        with mock.patch('builtins.input', return_value='2'):
            self.assertEqual(console_ui._stage2_6_web_access_gate({'hermes': {'browser_auth_configured': False}}), 'local_no_password')
        with mock.patch('builtins.input', return_value='3'):
            self.assertEqual(console_ui._stage2_6_web_access_gate({'hermes': {'browser_auth_configured': False}}), 'local_with_password')

        # 5. Web UI has Stage 2.6 access screen, pulsing terminal-action banner, and still ZERO password inputs
        self.assertIn('id="scr-access"', web_ui._INDEX_HTML)
        self.assertIn('id="terminal-action-banner"', web_ui._INDEX_HTML)
        self.assertIn('SWITCH TO YOUR LAUNCHING TERMINAL NOW', web_ui._INDEX_HTML)
        self.assertIn('value="lan_with_password"', web_ui._INDEX_HTML)
        self.assertIn('value="local_no_password"', web_ui._INDEX_HTML)
        self.assertIn('value="local_with_password"', web_ui._INDEX_HTML)
        self.assertNotIn('type="password"', web_ui._INDEX_HTML)

        # 6. Hermes version detection falls back cleanly to local pyproject.toml if --version times out
        repo_dir = fake_hhome / 'hermes-agent'
        repo_dir.mkdir(parents=True, exist_ok=True)
        (repo_dir / 'pyproject.toml').write_text('[project]\nname = "hermes-agent"\nversion = "1.0.6"\n', encoding='utf-8')
        with mock.patch.object(hermes_mgr, 'hermes_home', return_value=fake_hhome), \
             mock.patch.object(hermes_mgr, '_run', side_effect=subprocess.TimeoutExpired(['hermes', '--version'], 45.0)):
            vi = hermes_mgr.get_hermes_version_info('/fake/hermes')
            self.assertTrue(vi['installed'])
            self.assertEqual(vi['version'], '1.0.6')

    def test_16_console_uninstall_shows_docker_and_summary_before_confirm(self) -> None:
        from installer import console_ui
        import io
        from contextlib import redirect_stdout

        installed_snap = {
            'previous_state': {'status': 'COMMITTED_COMPLETE'},
            'recommended_mode': 'update',
            'available_actions': engine.compute_available_actions(
                hermes_installed=True,
                plugin_tiiny_integration=True,
                plugin_image_gen_tiiny=True,
                gateway_installed=True,
                previous_status='COMMITTED_COMPLETE',
            ),
            'os_tools': {
                'docker': True,
                'docker_info': {
                    'installed': True,
                    'status': 'ready',
                    'label': 'Ready (daemon accessible)',
                    'installed_by_installer': False,
                    'other_containers_count': 2,
                },
                'systemd_user_ready': True,
            },
            'tiiny_cli': {'installed': True, 'binary': '/fake/tiiny', 'version': '0.0.11', 'ready': True, 'device_ip': '192.168.1.50'},
            'hermes': {'installed': True, 'version': '1.0.6', 'browser_auth_configured': True},
            'integration': {'tiiny_gateway_active': True, 'tiiny_gateway_installed': True, 'plugin_tiiny_integration': True, 'plugin_image_gen_tiiny': True},
        }

        # 1. Full removal -> Docker menu MUST appear BEFORE final summary & DELETE ALL confirmation
        prompts_seen: list[str] = []
        answers = iter(['2', '1', ''])  # 2=Full Removal, 1=Keep Docker, ''=cancel at DELETE ALL

        def fake_input(prompt: str = '') -> str:
            prompts_seen.append(prompt)
            return next(answers)

        buf = io.StringIO()
        with mock.patch.object(engine, 'inspect_host', return_value=installed_snap), \
             mock.patch.object(engine, 'execute_install_pipeline') as m_exec, \
             mock.patch('builtins.input', side_effect=fake_input), \
             redirect_stdout(buf):
            rc = console_ui.run_console_wizard(RELEASE_ROOT, self.journal, preset_mode='uninstall', non_interactive=False)

        out = buf.getvalue()
        self.assertEqual(rc, 0)
        m_exec.assert_not_called()
        self.assertEqual(len(prompts_seen), 3)
        self.assertIn('Choose Docker option', prompts_seen[1])
        self.assertIn('DELETE ALL', prompts_seen[2])
        self.assertIn('WILL BE REMOVED:', out)
        self.assertIn('WILL BE PRESERVED (UNTOUCHED):', out)
        self.assertIn('Docker Engine & all containers/images (100% untouched)', out)
        self.assertIn('Detected 2 other non-Hermes Docker container(s)', out)

        # 2. Typing 'q' at Docker step cleanly cancels without executing pipeline
        answers_q = iter(['2', 'q'])
        with mock.patch.object(engine, 'inspect_host', return_value=installed_snap), \
             mock.patch.object(engine, 'execute_install_pipeline') as m_exec2, \
             mock.patch('builtins.input', side_effect=lambda _p='': next(answers_q)):
            rc_q = console_ui.run_console_wizard(RELEASE_ROOT, self.journal, preset_mode='uninstall', non_interactive=False)
        self.assertEqual(rc_q, 0)
        m_exec2.assert_not_called()

    def test_17_model_passport_delegation_compression_and_reasoning_guard(self) -> None:
        # 1. Dynamic delegation route builder (zero hardcoded keys, exact advanced-delegation schema)
        sample_rows = [
            {'id': 'Qwen/Qwen3.5-9B-Turbo', 'npu': 24.0, 'resident': True, 'desc': ''},
            {'id': 'Qwen/Qwen3.6-35B-A3B-Turbo', 'npu': 49.0, 'resident': False, 'desc': ''},
            {'id': 'Qwen/Qwen3-Coder-Next', 'npu': 94.0, 'resident': False, 'desc': ''},
            {'id': 'RecursiveSI/flint', 'npu': 52.0, 'resident': False, 'desc': ''},
            {'id': 'orcarouter/Qwen4-35B-A3B-Uncensored', 'npu': 48.0, 'resident': False, 'desc': ''},
        ]
        opts = hermes_mgr._build_dynamic_delegation_options(sample_rows)
        by_name = {o['name']: o for o in opts}
        self.assertEqual(by_name['fast']['model'], 'Qwen/Qwen3.5-9B-Turbo')
        self.assertEqual(by_name['general']['model'], 'Qwen/Qwen3.6-35B-A3B-Turbo')
        self.assertEqual(by_name['coding']['model'], 'Qwen/Qwen3-Coder-Next')
        self.assertEqual(by_name['deep_coding']['model'], 'RecursiveSI/flint')
        self.assertEqual(by_name['uncensored']['model'], 'orcarouter/Qwen4-35B-A3B-Uncensored')
        for o in opts:
            self.assertEqual(o['provider'], 'custom')
            self.assertEqual(o['base_url'], 'http://127.0.0.1:8767/v1')
            self.assertNotIn('api_key', o)

        # 2. Universal undeclared reasoning_effort clamp for brand-new models WITHOUT a saved profile
        sys.path.insert(0, str(RELEASE_ROOT / 'plugins'))
        try:
            import importlib
            mw = importlib.import_module('tiiny-integration.llm_middleware')
            svc = importlib.import_module('tiiny-integration.service')
            dr = importlib.import_module('tiiny-integration.core.dynamic_registry')
        finally:
            if str(RELEASE_ROOT / 'plugins') in sys.path:
                sys.path.remove(str(RELEASE_ROOT / 'plugins'))

        h64 = 'a' * 64
        fake_cat = {
            'schema': 1,
            'installed': [
                {
                    'id': 'brandnew/NewModel-40B',
                    'model_id': 'brandnew/NewModel-40B',
                    'status': 'downloaded',
                    'resident': False,
                    'npu_usage': 50.0,
                    'routes': ['text', 'tool_use'],
                }
            ],
            'tiiny_capabilities': {
                'schema': 1,
                'source': 'live_management',
                'execution_authorized': False,
                'requires_fresh_admission': True,
                'revision': h64,
                'models': {
                    'brandnew/NewModel-40B': {
                        'model': 'brandnew/NewModel-40B',
                        'schema': 1,
                        'installed_ready': True,
                        'status': 'downloaded',
                        'resident': False,
                        'routes': ['text', 'tool_use'],
                        'npu_usage': 50.0,
                        'model_type': 'Image-Text-to-Text',
                        'params': '40B',
                        'supported': ['Tool Use'],
                        'desc': 'Brand new 40B agentic reasoning model with 256K context.',
                        'execution_authorized': False,
                        'requires_fresh_admission': True,
                        'thinking': {
                            'resolved_modes': {
                                'default': {'wire_fields': {}},
                                'off': {'wire_fields': {'chat_template_kwargs': {'enable_thinking': False}}},
                                'on': {'wire_fields': {'chat_template_kwargs': {'enable_thinking': True}}},
                                'level:low': {'wire_fields': {'reasoning_effort': 'low'}},
                                'level:high': {'wire_fields': {'reasoning_effort': 'high'}},
                            }
                        },
                        'revision': 'b' * 64,
                    }
                },
            },
        }
        fake_list = {
            'object': 'list',
            'data': [
                {
                    'id': 'brandnew/NewModel-40B',
                    'tiiny_context': {
                        'schema': 1,
                        'model_id': 'brandnew/NewModel-40B',
                        'state': 'DECLARED',
                        'execution_authorized': False,
                        'binding_schema': 1,
                        'binding_revision': 'c' * 64,
                        'declared_tokens': 262144,
                        'management_reported_input_limit_tokens': 262144,
                    },
                }
            ],
        }
        reg = dr.DynamicRegistry(fake_cat, fake_list)
        rec = reg.records['brandnew/NewModel-40B']
        self.assertEqual(rec.params, '40B')
        self.assertIn('Brand new 40B', rec.description)
        self.assertEqual(rec.declared_context_window, 262144)

        class EmptyStore:
            def get(self, _m): return None
            def get_residency_mode(self): return 'multi_fit'

        rewritten = mw.rewrite_tiiny_request(
            {'model': 'brandnew/NewModel-40B', 'reasoning_effort': 'medium', 'messages': []},
            base_url='http://127.0.0.1:8767/v1',
            profile_store=EmptyStore(),
            registry=reg,
        )
        self.assertIsNotNone(rewritten)
        self.assertEqual(rewritten['request']['extra_body']['reasoning_effort'], 'low')
        self.assertNotIn('reasoning_effort', rewritten['request'])

        # 3. Prompt enhancer JSON unwrapper handles <think> + fenced JSON cleanly
        raw_pe = '<think>planning</think>\n```json\n{"prompt": "A vibrant cyberpunk cat with glowing neon sign HELLO"}\n```'
        self.assertEqual(svc._unwrap_pe_text(raw_pe, 'fallback'), 'A vibrant cyberpunk cat with glowing neon sign HELLO')

        # 4. plugin.yaml declares all 6 tools matching __init__.py
        pyaml = (RELEASE_ROOT / 'plugins/tiiny-integration/plugin.yaml').read_text(encoding='utf-8')
        for tool_name in ('tiiny_status', 'tiiny_models', 'tiiny_model_info', 'tiiny_image_generate', 'tiiny_sync_models', 'tiiny_profile'):
            self.assertIn(f'- {tool_name}', pyaml)

        # 5. Gateway strict 95% chat / 85% heavy-image NPU ceiling prevents 48%+49%=97% overload!
        sys.path.insert(0, str(RELEASE_ROOT / 'gateway'))
        try:
            import portable_gateway as pgw
        finally:
            if str(RELEASE_ROOT / 'gateway') in sys.path:
                sys.path.remove(str(RELEASE_ROOT / 'gateway'))
        rt = pgw.GatewayRuntime(device_url='http://127.0.0.1:9999', api_key='k', client_keys={'k'}, state_dir=self.tmp / 'gw-st', npu_limit=95.0)
        # Case A: 48% running + 49% target = 97% > 95% -> MUST evict Qwen4!
        v_97 = rt._select_npu_eviction_victims(
            running_rows=[{'model_id': 'orcarouter/Qwen4-35B-A3B-Uncensored', 'npu_usage': 48.0, 'last_inference_time': 100}],
            npu_by_id={'orcarouter/Qwen4-35B-A3B-Uncensored': 48.0, 'Qwen/Qwen3.6-35B-A3B-Turbo': 49.0},
            target_model='Qwen/Qwen3.6-35B-A3B-Turbo',
            target_npu=49.0,
            budget_limit=95.0,
        )
        self.assertEqual(v_97, ['orcarouter/Qwen4-35B-A3B-Uncensored'])
        # Case B: 24% running + 49% target = 73% <= 95% -> fits cleanly, zero eviction!
        v_fit = rt._select_npu_eviction_victims(
            running_rows=[{'model_id': 'Qwen/Qwen3.5-9B-Turbo', 'npu_usage': 24.0, 'last_inference_time': 100}],
            npu_by_id={'Qwen/Qwen3.5-9B-Turbo': 24.0, 'Qwen/Qwen3.6-35B-A3B-Turbo': 49.0},
            target_model='Qwen/Qwen3.6-35B-A3B-Turbo',
            target_npu=49.0,
            budget_limit=95.0,
        )
        self.assertEqual(v_fit, [])
        # Case C: Any image generation model (e.g. 22% flux-3 with 49%+21%=70% resident -> 92% > 85%) MUST evict LRU!
        v_flux = rt._select_npu_eviction_victims(
            running_rows=[
                {'model_id': 'Qwen/Qwen3.6-35B-A3B-Turbo', 'npu_usage': 49.0, 'last_inference_time': 200},
                {'model_id': 'Qwen/Qwen3.5-9B-Turbo', 'npu_usage': 21.0, 'last_inference_time': 100},
            ],
            npu_by_id={'Qwen/Qwen3.6-35B-A3B-Turbo': 49.0, 'Qwen/Qwen3.5-9B-Turbo': 21.0},
            target_model='black-forest-labs/flux-3-image-klein',
            target_npu=22.0,
            budget_limit=85.0,
        )
        self.assertEqual(v_flux, ['Qwen/Qwen3.5-9B-Turbo'])
        # Case D: Heavy image 52% + 36% running = 88% > 85% ceiling -> MUST evict!
        v_img = rt._select_npu_eviction_victims(
            running_rows=[{'model_id': 'some/36B', 'npu_usage': 36.0, 'last_inference_time': 100}],
            npu_by_id={'some/36B': 36.0},
            target_model='abenzerps/Qwen-Image-2.1-Uncensored-Quantized',
            target_npu=52.0,
            budget_limit=85.0,
        )
        self.assertEqual(v_img, ['some/36B'])
        # Case E: Ephemeral media classification releases both image models AND PE-T2I/PE-I2I enhancers
        self.assertTrue(rt.is_ephemeral_media_model('black-forest-labs/flux-3-image-klein', '/v1/images/generations'))
        self.assertTrue(rt.is_ephemeral_media_model('Qwen/Qwen-Image-2.1-PE-T2I', '/v1/chat/completions'))
        self.assertTrue(rt.is_ephemeral_media_model('Qwen/Qwen-Image-2.1-PE-I2I', '/v1/chat/completions'))
        self.assertFalse(rt.is_ephemeral_media_model('Qwen/Qwen3.6-35B-A3B-Turbo', '/v1/chat/completions'))

        # Case F: Live user-configurable NPU limits in ModelProfileStore hot-reload in GatewayRuntime with zero restart!
        prof_path = self.tmp / 'live-npu-profiles.json'
        store = svc.ModelProfileStore(prof_path)
        self.assertEqual(store.get_npu_limits(), {'chat_limit_percent': 95.0, 'image_limit_percent': 85.0})
        rt_live = pgw.GatewayRuntime(
            device_url='http://127.0.0.1:9999',
            api_key='k',
            client_keys={'k'},
            state_dir=self.tmp / 'gw-live',
            npu_limit=95.0,
            image_npu_limit=85.0,
            profile_path=prof_path,
        )
        self.assertEqual(rt_live.health_dict()['npu_limit_percent'], 95.0)
        self.assertEqual(rt_live.health_dict()['image_npu_limit_percent'], 85.0)
        # Update limits -> immediate effect without recreating GatewayRuntime!
        updated = store.set_npu_limits(chat_limit_percent=90.0, image_limit_percent=78.0)
        self.assertEqual(updated, {'chat_limit_percent': 90.0, 'image_limit_percent': 78.0})
        h_after = rt_live.health_dict()
        self.assertEqual(h_after['npu_limit_percent'], 90.0)
        self.assertEqual(h_after['image_npu_limit_percent'], 78.0)
        self.assertEqual(h_after['heavy_image_npu_limit_percent'], 78.0)
        # Bounds validation rejects out-of-range values
        with self.assertRaises(ValueError):
            store.set_npu_limits(chat_limit_percent=40.0)
        with self.assertRaises(ValueError):
            store.set_npu_limits(image_limit_percent=105.0)
        # Reset restores defaults immediately
        store.reset_npu_limits()
        h_reset = rt_live.health_dict()
        self.assertEqual(h_reset['npu_limit_percent'], 95.0)
        self.assertEqual(h_reset['image_npu_limit_percent'], 85.0)
        # Dashboard UI exposes NPU limits controls
        dash_js = (RELEASE_ROOT / 'plugins/tiiny-integration/dashboard/dist/index.js').read_text(encoding='utf-8')
        self.assertIn('/limits', dash_js)
        self.assertIn('Apply NPU Limits', dash_js)
        self.assertIn('Defaults (95% / 85%)', dash_js)
        # CLI parser builds and renders help cleanly (catches unescaped '%' in argparse help strings!)
        import argparse
        tiiny_init = sys.modules[svc.__package__]
        cli_p = argparse.ArgumentParser(prog='tiiny')
        tiiny_init._setup_cli(cli_p)
        help_txt = cli_p.format_help()
        self.assertIn('limits', help_txt)
        # Also verify subparser help formatting catches unescaped '%' in subparser options!
        for action in cli_p._subparsers._actions:
            if isinstance(action, argparse._SubParsersAction):
                for sub_p in action.choices.values():
                    sub_p.format_help()
        ns = cli_p.parse_args(['limits', '--chat', '90', '--image', '80'])
        self.assertEqual(ns.tiiny_action, 'limits')
        self.assertEqual(ns.chat_limit_percent, 90.0)
        self.assertEqual(ns.image_limit_percent, 80.0)
        # Prompt section NEVER truncates Orchestration & Safety Rules even with 40 installed models
        ps_mod = importlib.import_module(f'{svc.__package__}.prompt_section')
        fake_st = {'ok': True, 'gateway_health': {'version': '0.8.4', 'phase': 'idle', 'npu_limit_percent': 95, 'resident_allocated_percent': 24, 'available_headroom_percent': 71}, 'resident_models': ['m/0'], 'residency_mode': 'multi_fit'}
        fake_ml = {'ok': True, 'models': [{'model_id': f'org/Very-Long-Model-Name-{i:02d}-Turbo', 'routes': ['text'], 'npu_usage': 25, 'declared_input_limit': 131072, 'thinking_modes': ['off', 'on'], 'resident': False} for i in range(40)]}
        rendered = ps_mod.build_tiiny_prompt_section(status_fn=lambda: fake_st, models_fn=lambda: fake_ml, docker_ready=True)
        self.assertLessEqual(len(rendered), 3150)  # Strictly under Hermes core's 3200-char hard skip limit!
        self.assertIn('ALWAYS pass `--rm`', rendered)
        self.assertIn('4. For images, prefer `tiiny_image_generate`', rendered)
        self.assertIn('MEDIA:<path>', rendered)
        # Client-disconnect detector cleanly detects peer close so cancelled chats immediately free NPU
        import socket as _sock
        s1, s2 = _sock.socketpair()
        try:
            self.assertFalse(pgw._client_disconnected(s1))
            s2.close()
            self.assertTrue(pgw._client_disconnected(s1))
        finally:
            s1.close()

        # Case G: Dynamic per-model Thinking/Effort/Vision capability sync into config.yaml + middleware guards
        cs_mod = importlib.import_module(f'{svc.__package__}.core.config_sync')
        dig = 'b' * 64

        def _cap_row(mid: str, *, npu: float, mtype: str, inp: str, modes: dict) -> dict:
            return {
                'model': mid, 'schema': 1, 'installed_ready': True, 'status': 'downloaded', 'resident': False,
                'routes': ['text', 'tool_use'], 'npu_usage': npu, 'model_type': mtype, 'input': inp,
                'thinking': {'resolved_modes': modes}, 'execution_authorized': False,
                'requires_fresh_admission': True, 'revision': dig,
            }

        def _oai_row(mid: str, ctx: int) -> dict:
            return {
                'id': mid, 'context_window': ctx, 'tiiny_context': {
                    'schema': 1, 'model_id': mid, 'state': 'DECLARED', 'execution_authorized': False,
                    'binding_schema': 1, 'binding_revision': dig, 'declared_tokens': ctx,
                    'management_reported_input_limit_tokens': ctx,
                },
            }

        cap_cat = {
            'schema': 1,
            'installed': [
                {'id': 'Qwen/Qwen3-Coder-Next', 'status': 'downloaded'},
                {'id': 'Qwen/Qwen3.5-9B-Turbo', 'status': 'downloaded'},
                {'id': 'Qwen/Qwen3.6-35B-A3B-Turbo', 'status': 'downloaded'},
                {'id': 'orcarouter/Qwen4-35B-A3B-Uncensored', 'status': 'downloaded'},
            ],
            'tiiny_capabilities': {
                'schema': 1, 'source': 'live_management', 'execution_authorized': False,
                'requires_fresh_admission': True, 'revision': dig,
                'models': {
                    'Qwen/Qwen3-Coder-Next': _cap_row(
                        'Qwen/Qwen3-Coder-Next', npu=94.0, mtype='Text Generation', inp='Text',
                        modes={'default': {'wire_fields': {}}, 'off': {'wire_fields': {}}},
                    ),
                    'Qwen/Qwen3.5-9B-Turbo': _cap_row(
                        'Qwen/Qwen3.5-9B-Turbo', npu=24.0, mtype='Image-Text-to-Text', inp='Text, Image',
                        modes={
                            'default': {'wire_fields': {}},
                            'off': {'wire_fields': {'chat_template_kwargs': {'enable_thinking': False}}},
                            'on': {'wire_fields': {'chat_template_kwargs': {'enable_thinking': True}}},
                        },
                    ),
                    'Qwen/Qwen3.6-35B-A3B-Turbo': _cap_row(
                        'Qwen/Qwen3.6-35B-A3B-Turbo', npu=49.0, mtype='Image-Text-to-Text', inp='Text, Image',
                        modes={
                            'default': {'wire_fields': {}},
                            'off': {'wire_fields': {'chat_template_kwargs': {'enable_thinking': False}}},
                            'on': {'wire_fields': {'chat_template_kwargs': {'enable_thinking': True}}},
                            'level:low': {'wire_fields': {'reasoning_effort': 'low'}},
                        },
                    ),
                    'orcarouter/Qwen4-35B-A3B-Uncensored': _cap_row(
                        'orcarouter/Qwen4-35B-A3B-Uncensored', npu=48.0, mtype='Image-Text-to-Text', inp='Text, Image',
                        modes={
                            'default': {'wire_fields': {}},
                            'off': {'wire_fields': {'chat_template_kwargs': {'enable_thinking': False}}},
                            'on': {'wire_fields': {'chat_template_kwargs': {'enable_thinking': True}}},
                            'level:low': {'wire_fields': {'reasoning_effort': 'low'}},
                            'level:high': {'wire_fields': {'reasoning_effort': 'high'}},
                            'level:xhigh': {'wire_fields': {'reasoning_effort': 'xhigh'}},
                        },
                    ),
                },
            },
        }
        cap_list = {
            'object': 'list',
            'data': [
                _oai_row('Qwen/Qwen3-Coder-Next', 131072),
                _oai_row('Qwen/Qwen3.5-9B-Turbo', 131072),
                _oai_row('Qwen/Qwen3.6-35B-A3B-Turbo', 262144),
                _oai_row('orcarouter/Qwen4-35B-A3B-Uncensored', 262144),
            ],
        }
        cap_reg = dr.DynamicRegistry(cap_cat, cap_list)
        prov_entry, ov_map = cs_mod.build_tiiny_provider_capabilities(cap_reg)
        self.assertEqual(prov_entry['name'], 'Tiiny Pocket Lab')
        self.assertFalse(ov_map['Qwen/Qwen3-Coder-Next']['supports_reasoning'])
        self.assertFalse(ov_map['Qwen/Qwen3-Coder-Next']['supports_vision'])
        self.assertEqual(prov_entry['models']['Qwen/Qwen3-Coder-Next']['reasoning_efforts'], ['none'])
        self.assertTrue(ov_map['Qwen/Qwen3.5-9B-Turbo']['supports_reasoning'])
        self.assertEqual(prov_entry['models']['Qwen/Qwen3.5-9B-Turbo']['reasoning_efforts'], ['none'])
        self.assertEqual(prov_entry['models']['Qwen/Qwen3.6-35B-A3B-Turbo']['reasoning_efforts'], ['none', 'low'])
        self.assertEqual(prov_entry['models']['orcarouter/Qwen4-35B-A3B-Uncensored']['reasoning_efforts'], ['none', 'low', 'high', 'xhigh'])

        # Middleware translates toggle-only effort -> enable_thinking=True and strips effort on non-thinking models
        rw_toggle = mw.rewrite_tiiny_request(
            {'model': 'Qwen/Qwen3.5-9B-Turbo', 'reasoning_effort': 'medium', 'messages': []},
            base_url='http://127.0.0.1:8767/v1',
            profile_store=EmptyStore(),
            registry=cap_reg,
        )
        self.assertIsNotNone(rw_toggle)
        self.assertEqual(rw_toggle['request']['extra_body']['chat_template_kwargs']['enable_thinking'], True)
        self.assertNotIn('reasoning_effort', rw_toggle['request'])

        rw_coder = mw.rewrite_tiiny_request(
            {'model': 'Qwen/Qwen3-Coder-Next', 'reasoning_effort': 'medium', 'messages': []},
            base_url='http://127.0.0.1:8767/v1',
            profile_store=EmptyStore(),
            registry=cap_reg,
        )
        self.assertIsNotNone(rw_coder)
        self.assertNotIn('reasoning_effort', rw_coder['request'])

        # Case H: Automatic capability-only sync updates config.yaml non-destructively & detects new models
        cfg_file = self.tmp / 'auto-sync-config.yaml'
        cfg_file.write_text(
            'model:\n  default: Qwen/Qwen3.6-35B-A3B-Turbo\n  provider: custom\n  base_url: http://127.0.0.1:8767/v1\n'
            'agent:\n  reasoning_effort: medium\n',
            encoding='utf-8',
        )

        class FakeGwForAutoSync:
            base_url = 'http://127.0.0.1:8767'
            def health(self): return {'ok': True, 'uncertain': False}
            def catalog(self): return cap_cat
            def models(self): return cap_list

        res_auto1 = svc.sync_tiiny_capabilities_only(client=FakeGwForAutoSync(), config_path=cfg_file)
        self.assertTrue(res_auto1['ok'])
        self.assertTrue(res_auto1['modified'])
        self.assertEqual(res_auto1['capabilities_synced'], 4)
        cfg_written = cfg_file.read_text(encoding='utf-8')
        self.assertIn('sequential_call: 1800', cfg_written)
        self.assertIn('concurrent_batch: 1800', cfg_written)
        # 2nd run with identical inventory -> 0-write no-op!
        res_auto2 = svc.sync_tiiny_capabilities_only(client=FakeGwForAutoSync(), config_path=cfg_file)
        self.assertTrue(res_auto2['ok'])
        self.assertFalse(res_auto2['modified'])
        self.assertEqual(res_auto2['status'], 'CAPABILITIES_UP_TO_DATE')
        # CLI parser accepts `sync --capabilities-only`
        ns_sync = cli_p.parse_args(['sync', '--capabilities-only', '--json'])
        self.assertEqual(ns_sync.tiiny_action, 'sync')
        self.assertTrue(ns_sync.capabilities_only)
        # Gateway chat capability signature detects newly added model
        sig_a = rt._compute_chat_caps_sig(cap_cat['tiiny_capabilities']['models'], cap_list['data'])
        models_plus = dict(cap_cat['tiiny_capabilities']['models'])
        models_plus['brandnew/Model-X'] = _cap_row(
            'brandnew/Model-X', npu=30.0, mtype='Text Generation', inp='Text',
            modes={'default': {'wire_fields': {}}, 'off': {'wire_fields': {}}},
        )
        sig_b = rt._compute_chat_caps_sig(models_plus, cap_list['data'])
        self.assertNotEqual(sig_a, sig_b)

        # Case I: Image model metadata forwarding (image_size, default_steps, default_guidance_scale, load_time),
        # structured image_parameters in tiiny_model_info / tiiny_models, flux-3 guidance_scale guard, and 600s image timeout.
        img_cat_models = {
            'HiDream-ai/HiDream-O1-Image-Dev': {
                'model': 'HiDream-ai/HiDream-O1-Image-Dev',
                'schema': 1,
                'installed_ready': True,
                'status': 'downloaded',
                'resident': False,
                'routes': ['image_generate'],
                'npu_usage': 23.0,
                'thinking': {'resolved_modes': {'default': {'wire_fields': {}}, 'off': {'wire_fields': {}}}},
                'model_type': 'Text-to-Image',
                'params': '9B',
                'input': 'Text,Image',
                'output': 'Image',
                'supported': [],
                'desc': 'HiDream distilled image model.',
                'image_size': '2048x2048 (recommended)',
                'default_steps': 28,
                'default_guidance_scale': 1.0,
                'load_time': 4.0,
                'execution_authorized': False,
                'requires_fresh_admission': True,
                'revision': 'a' * 64,
            },
            'black-forest-labs/flux-3-image-klein': {
                'model': 'black-forest-labs/flux-3-image-klein',
                'schema': 1,
                'installed_ready': True,
                'status': 'downloaded',
                'resident': False,
                'routes': ['image_generate'],
                'npu_usage': 22.0,
                'thinking': {'resolved_modes': {'default': {'wire_fields': {}}, 'off': {'wire_fields': {}}}},
                'model_type': 'Text-to-Image',
                'params': '5.6B',
                'input': 'Text,Image',
                'output': 'Image',
                'supported': ['Image Editing'],
                'desc': 'It works in 16 sampling steps without guidance and can combine up to ten reference images.',
                'image_size': '',
                'default_steps': None,
                'default_guidance_scale': None,
                'load_time': 5.0,
                'execution_authorized': False,
                'requires_fresh_admission': True,
                'revision': 'b' * 64,
            },
            'Qwen/Qwen-Image-2.1-PE-T2I': {
                'model': 'Qwen/Qwen-Image-2.1-PE-T2I',
                'schema': 1,
                'installed_ready': True,
                'status': 'downloaded',
                'resident': False,
                'routes': ['prompt_enhance'],
                'npu_usage': 19.0,
                'thinking': {'resolved_modes': {'default': {'wire_fields': {}}, 'off': {'wire_fields': {}}}},
                'model_type': 'Text Generation',
                'params': '7B',
                'input': 'Text',
                'output': 'Text',
                'supported': ['Prompt Enhance'],
                'desc': 'Prompt enhancer for text-to-image.',
                'image_size': '',
                'default_steps': None,
                'default_guidance_scale': None,
                'load_time': 9.0,
                'execution_authorized': False,
                'requires_fresh_admission': True,
                'revision': 'd' * 64,
            },
            'Qwen/Qwen-Image-2.1-PE-I2I': {
                'model': 'Qwen/Qwen-Image-2.1-PE-I2I',
                'schema': 1,
                'installed_ready': True,
                'status': 'downloaded',
                'resident': False,
                'routes': ['prompt_enhance'],
                'npu_usage': 19.0,
                'thinking': {'resolved_modes': {'default': {'wire_fields': {}}, 'off': {'wire_fields': {}}}},
                'model_type': 'Image-Text-to-Text',
                'params': '7B',
                'input': 'Text,Image',
                'output': 'Text',
                'supported': ['Prompt Enhance'],
                'desc': 'Vision prompt enhancer for image editing.',
                'image_size': '',
                'default_steps': None,
                'default_guidance_scale': None,
                'load_time': 19.0,
                'execution_authorized': False,
                'requires_fresh_admission': True,
                'revision': 'e' * 64,
            },
        }
        img_cat = {
            'schema': 1,
            'installed': [
                {'id': mid, 'model_id': mid, 'status': 'downloaded', 'resident': False, 'routes': row['routes']}
                for mid, row in img_cat_models.items()
            ],
            'tiiny_capabilities': {
                'schema': 1,
                'source': 'live_management',
                'execution_authorized': False,
                'requires_fresh_admission': True,
                'revision': 'c' * 64,
                'models': img_cat_models,
            },
        }
        img_list = {'object': 'list', 'data': []}

        class FakeGwImg:
            base_url = 'http://127.0.0.1:8767'
            def catalog(self): return img_cat
            def models(self): return img_list

        info_hi = svc.inspect_tiiny_model('HiDream-O1-Image-Dev', client=FakeGwImg())
        self.assertTrue(info_hi['ok'])
        self.assertEqual(info_hi['load_time_seconds'], 4.0)
        self.assertEqual(info_hi['image_parameters']['declared_image_size'], '2048x2048 (recommended)')
        self.assertEqual(info_hi['image_parameters']['tiinyos_declared_steps'], 28)
        self.assertEqual(info_hi['image_parameters']['tiinyos_declared_guidance_scale'], 1.0)
        self.assertTrue(info_hi['image_parameters']['supports_negative_prompt'])
        self.assertEqual(info_hi['image_parameters']['max_reference_images'], 10)

        info_fl = svc.inspect_tiiny_model('flux-3-image-klein', client=FakeGwImg())
        self.assertTrue(info_fl['ok'])
        self.assertFalse(info_fl['image_parameters']['supports_negative_prompt'])
        self.assertEqual(info_fl['image_parameters']['tool_default_steps'], 16)
        self.assertIn('rejects guidance_scale != 1', info_fl['image_parameters']['guidance_scale_policy'])

        listed_img = svc.list_tiiny_models(modality='image_generate', client=FakeGwImg())
        self.assertTrue(listed_img['ok'])
        self.assertEqual(listed_img['count'], 2)
        self.assertIn('image_parameters', listed_img['models'][0])

        # Verify portable_gateway.py uses live user-configurable image timeout and keeps client disconnect cancel
        gw_src = (RELEASE_ROOT / 'gateway' / 'portable_gateway.py').read_text(encoding='utf-8')
        self.assertIn("req_timeout = live_img_timeout if path == '/v1/images/generations'", gw_src)
        self.assertIn("'default_steps': def_steps", gw_src)
        self.assertIn("'image_size': raw_image_size", gw_src)

        # Verify flux-3 strips invalid guidance_scale=0.0 and negative_prompt before posting upstream
        captured_payloads: list[dict] = []

        class FakeResp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, _n=-1):
                import base64
                return json.dumps({'data': [{'b64_json': base64.b64encode(b'\x89PNG\r\n\x1a\nfakepng').decode('ascii')}]}).encode('utf-8')

        class FakeOpener:
            def open(self, req, timeout=None):
                captured_payloads.append(json.loads(req.data.decode('utf-8')))
                return FakeResp()

        with mock.patch.object(svc.urllib.request, 'build_opener', return_value=FakeOpener()), \
             mock.patch.object(svc, 'resolve_hermes_home', return_value=self.tmp):
            gen_res = svc.generate_tiiny_image(
                prompt='A detailed cinematic mountain landscape at golden hour with dramatic clouds and pine trees in the foreground',
                model='black-forest-labs/flux-3-image-klein',
                enhance='false',
                guidance_scale=0.0,
                negative_prompt='blurry',
                client=FakeGwImg(),
            )
        self.assertTrue(gen_res['ok'], gen_res)
        self.assertFalse(gen_res['enhancer_used'])
        self.assertIn('enhance=false', gen_res['enhancer_status'])
        self.assertEqual(len(captured_payloads), 1)
        self.assertNotIn('guidance_scale', captured_payloads[0])
        self.assertNotIn('negative_prompt', captured_payloads[0])

        # Verify enhance="auto" on already-detailed English prompt reports honest enhancer_status
        with mock.patch.object(svc.urllib.request, 'build_opener', return_value=FakeOpener()), \
             mock.patch.object(svc, 'resolve_hermes_home', return_value=self.tmp):
            gen_auto = svc.generate_tiiny_image(
                prompt='A detailed minimalist neon blue fox logo on a dark charcoal background with clean symmetrical vector geometry and sharp glowing edges',
                model='black-forest-labs/flux-3-image-klein',
                enhance='auto',
                client=FakeGwImg(),
            )
        self.assertTrue(gen_auto['ok'], gen_auto)
        self.assertFalse(gen_auto['enhancer_used'])
        self.assertIn('enhance=auto skipped', gen_auto['enhancer_status'])

        # Verify Image-to-Image editing with MEDIA: path passes multimodal image_url to PE-I2I AND image data URI to /v1/images/generations
        src_png = self.tmp / 'src_fox.png'
        src_png.write_bytes(b'\x89PNG\r\n\x1a\nsourceimgbytes')
        i2i_calls: list[tuple[str, dict]] = []

        class FakeI2IResp:
            def __init__(self, body_obj: dict):
                self._body = json.dumps(body_obj).encode('utf-8')
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, _n=-1): return self._body

        class FakeI2IOpener:
            def open(self, req, timeout=None):
                import base64
                payload = json.loads(req.data.decode('utf-8'))
                i2i_calls.append((req.full_url, payload))
                if req.full_url.endswith('/v1/chat/completions'):
                    return FakeI2IResp({'choices': [{'message': {'content': 'Change the neon blue fox glow to bright golden amber while keeping the dark background.'}}]})
                return FakeI2IResp({'data': [{'b64_json': base64.b64encode(b'\x89PNG\r\n\x1a\neditedpng').decode('ascii')}]})

        with mock.patch.object(svc.urllib.request, 'build_opener', return_value=FakeI2IOpener()), \
             mock.patch.object(svc, 'resolve_hermes_home', return_value=self.tmp):
            gen_edit = svc.generate_tiiny_image(
                prompt='Перекрась лиса в золотой неон',
                model='black-forest-labs/flux-3-image-klein',
                enhance='true',
                image_url=f'MEDIA:{src_png}',
                client=FakeGwImg(),
            )
        self.assertTrue(gen_edit['ok'], gen_edit)
        self.assertTrue(gen_edit['enhancer_used'])
        self.assertEqual(gen_edit['enhancer_model'], 'Qwen/Qwen-Image-2.1-PE-I2I')
        self.assertEqual(len(i2i_calls), 2)
        pe_url, pe_payload = i2i_calls[0]
        self.assertTrue(pe_url.endswith('/v1/chat/completions'))
        self.assertEqual(pe_payload['model'], 'Qwen/Qwen-Image-2.1-PE-I2I')
        user_parts = pe_payload['messages'][1]['content']
        self.assertIsInstance(user_parts, list)
        self.assertEqual(user_parts[0]['type'], 'image_url')
        self.assertTrue(user_parts[0]['image_url']['url'].startswith('data:image/png;base64,'))
        self.assertEqual(user_parts[1]['type'], 'text')
        gen_url, gen_payload = i2i_calls[1]
        self.assertTrue(gen_url.endswith('/v1/images/generations'))
        self.assertTrue(gen_payload['image'].startswith('data:image/png;base64,'))

        # Case J: Gateway authoritative `single_model` residency enforcement (both cold-load and fast-path!)
        sm_prof = self.tmp / 'single-model-profiles.json'
        sm_prof.write_text(
            json.dumps({'schema': 1, 'gateway_settings': {'residency_mode': 'multi_fit', 'npu_chat_limit_percent': 95.0, 'npu_image_limit_percent': 85.0}, 'models': {}}),
            encoding='utf-8',
        )
        rt_sm = pgw.GatewayRuntime(
            device_url='http://127.0.0.1:9',
            api_key='k',
            client_keys=set(),
            state_dir=self.tmp / 'gw-sm-state',
            profile_path=sm_prof,
        )
        self.assertEqual(rt_sm.health_dict()['residency_mode'], 'multi_fit')
        running_1 = [{'model_id': 'Qwen/Qwen3.6-35B-A3B-Turbo', 'npu_usage': 49.0, 'last_inference_time': 100.0}]
        npu_map = {'Qwen/Qwen3.6-35B-A3B-Turbo': 49.0, 'Qwen/Qwen3.5-9B-Turbo': 24.0}
        # In multi_fit, 49% + 24% = 73% <= 95% -> keep both resident
        self.assertEqual(
            rt_sm._select_npu_eviction_victims(
                running_rows=running_1, npu_by_id=npu_map,
                target_model='Qwen/Qwen3.5-9B-Turbo', target_npu=24.0, budget_limit=95.0, residency_mode='multi_fit',
            ),
            [],
        )
        # Switch to single_model via profiles file -> hot-reloads immediately without restart!
        sm_prof.write_text(
            json.dumps({'schema': 1, 'gateway_settings': {'residency_mode': 'single_model', 'npu_chat_limit_percent': 95.0, 'npu_image_limit_percent': 85.0}, 'models': {}}),
            encoding='utf-8',
        )
        self.assertEqual(rt_sm.health_dict()['residency_mode'], 'single_model')
        # In single_model, even 49% + 24% <= 95% MUST evict Qwen3.6 so only 1 model sits on NPU
        self.assertEqual(
            rt_sm._select_npu_eviction_victims(
                running_rows=running_1, npu_by_id=npu_map,
                target_model='Qwen/Qwen3.5-9B-Turbo', target_npu=24.0, budget_limit=95.0, residency_mode='single_model',
            ),
            ['Qwen/Qwen3.6-35B-A3B-Turbo'],
        )
        # Fast-path when 2 models were ALREADY resident before switching to single_model: evicts the other one!
        evicted_fast: list[list[str]] = []
        running_2 = [
            {'model_id': 'Qwen/Qwen3.6-35B-A3B-Turbo', 'npu_usage': 49.0},
            {'model_id': 'Qwen/Qwen3.5-9B-Turbo', 'npu_usage': 24.0},
        ]
        with mock.patch.object(rt_sm, '_running_instances', return_value=running_2), \
             mock.patch.object(rt_sm, '_evict_models_sync', side_effect=lambda v, **_kw: evicted_fast.append(list(v))):
            ok_ld, launched, code, _msg = rt_sm.ensure_model_loaded('Qwen/Qwen3.6-35B-A3B-Turbo')
        self.assertTrue(ok_ld)
        self.assertFalse(launched)
        self.assertEqual(code, 200)
        self.assertEqual(evicted_fast, [['Qwen/Qwen3.5-9B-Turbo']])

        # Case K: Live user-configurable timeouts (profiles + config.yaml + gateway hot-reload + CLI + Dashboard UI)
        to_res = svc.manage_timeouts(
            image_generation_timeout_seconds=1200,
            hermes_tool_timeout_seconds=1500,
            profile_path=sm_prof,
            config_path=cfg_file,
        )
        self.assertTrue(to_res['ok'], to_res)
        self.assertTrue(to_res['updated'])
        self.assertTrue(to_res['config_synced'])
        self.assertEqual(to_res['image_generation_timeout_seconds'], 1200)
        self.assertEqual(to_res['hermes_tool_timeout_seconds'], 1500)
        self.assertEqual(rt_sm.health_dict()['image_timeout_seconds'], 1200)
        self.assertIn('sequential_call: 1500', cfg_file.read_text(encoding='utf-8'))
        # Guard: tool timeout < image timeout must fail cleanly
        bad_to = svc.manage_timeouts(
            image_generation_timeout_seconds=1500,
            hermes_tool_timeout_seconds=900,
            profile_path=sm_prof,
            config_path=cfg_file,
        )
        self.assertFalse(bad_to['ok'])
        # Reset restores 1500s / 1800s defaults immediately
        rst_to = svc.manage_timeouts(reset=True, profile_path=sm_prof, config_path=cfg_file)
        self.assertTrue(rst_to['ok'])
        self.assertEqual(rst_to['image_generation_timeout_seconds'], 1500)
        self.assertEqual(rst_to['hermes_tool_timeout_seconds'], 1800)
        self.assertEqual(rt_sm.health_dict()['image_timeout_seconds'], 1500)
        self.assertIn('sequential_call: 1800', cfg_file.read_text(encoding='utf-8'))
        # CLI parser & Dashboard UI expose timeouts cleanly
        ns_to = cli_p.parse_args(['timeouts', '--image', '1200', '--tool', '1500', '--json'])
        self.assertEqual(ns_to.tiiny_action, 'timeouts')
        self.assertEqual(ns_to.image_generation_timeout_seconds, 1200)
        self.assertEqual(ns_to.hermes_tool_timeout_seconds, 1500)
        dash_js2 = (RELEASE_ROOT / 'plugins' / 'tiiny-integration' / 'dashboard' / 'dist' / 'index.js').read_text(encoding='utf-8')
        self.assertIn('/timeouts', dash_js2)
        self.assertIn('Apply Timeouts', dash_js2)
        self.assertIn('Defaults (1500s / 1800s)', dash_js2)

        # Case L: Default Chat Model dropdown/button + Remember Last Chat (primary-only) + two-read auto-heal
        import sqlite3
        def_hhome = self.tmp / 'def-model-home'
        def_hhome.mkdir(parents=True, exist_ok=True)
        def_cfg = def_hhome / 'config.yaml'
        def_cfg.write_text(
            'model:\n'
            '  provider: custom\n'
            '  base_url: http://127.0.0.1:8767/v1\n'
            '  default: Qwen/Qwen3.6-35B-A3B-Turbo\n'
            'agent:\n'
            '  reasoning_effort: medium\n',
            encoding='utf-8',
        )
        def_prof = def_hhome / 'tiiny-model-profiles.json'
        def_db = def_hhome / 'state.db'
        conn = sqlite3.connect(str(def_db))
        conn.execute('CREATE TABLE sessions (id TEXT PRIMARY KEY, parent_session_id TEXT)')
        conn.execute("INSERT INTO sessions (id, parent_session_id) VALUES ('local-primary-1', NULL)")
        conn.execute("INSERT INTO sessions (id, parent_session_id) VALUES ('20261218_sub_1', 'local-primary-1')")
        conn.commit()
        conn.close()

        def _make_def_cat(models_dict: dict) -> tuple[dict, dict]:
            cat = {
                'schema': 1,
                'installed': [
                    {
                        'id': mid,
                        'model_id': mid,
                        'status': row['status'],
                        'resident': row['resident'],
                        'routes': row['routes'],
                    }
                    for mid, row in models_dict.items()
                ],
                'tiiny_capabilities': {
                    'schema': 1,
                    'source': 'live_management',
                    'execution_authorized': False,
                    'requires_fresh_admission': True,
                    'revision': 'f' * 64,
                    'models': models_dict,
                },
            }
            lst = {
                'object': 'list',
                'data': [
                    {'id': mid, 'status': row['status']}
                    for mid, row in models_dict.items()
                    if 'text' in row['routes']
                ],
            }
            return cat, lst

        def _row(mid: str, *, routes: list[str], npu: float, resident: bool = False, ctx: int = 131072, modes: list[str] | None = None) -> dict:
            resolved = {m: {'wire_fields': {}} for m in (modes or ['default'])}
            return {
                'model': mid,
                'schema': 1,
                'installed_ready': True,
                'status': 'downloaded',
                'resident': resident,
                'routes': routes,
                'npu_usage': npu,
                'declared_input_limit': ctx,
                'declared_context_window': ctx,
                'thinking': {'resolved_modes': resolved},
                'execution_authorized': False,
                'requires_fresh_admission': True,
                'revision': 'a' * 64,
            }

        def_models_map = {
            'Qwen/Qwen3.6-35B-A3B-Turbo': _row(
                'Qwen/Qwen3.6-35B-A3B-Turbo',
                routes=['text', 'tool_use'],
                npu=49.0,
                resident=True,
                modes=['default', 'off', 'on', 'level:low', 'level:medium', 'level:high'],
            ),
            'orcarouter/Qwen4-35B-A3B-Uncensored': _row(
                'orcarouter/Qwen4-35B-A3B-Uncensored',
                routes=['text', 'tool_use'],
                npu=48.0,
                modes=['default', 'off', 'on', 'level:low', 'level:high', 'level:xhigh'],
            ),
            'Qwen/Qwen3-Coder-Next': _row(
                'Qwen/Qwen3-Coder-Next',
                routes=['text', 'tool_use'],
                npu=94.0,
                modes=['default'],
            ),
            'Qwen/Qwen3.5-9B-Turbo': _row(
                'Qwen/Qwen3.5-9B-Turbo',
                routes=['text', 'tool_use'],
                npu=24.0,
                resident=True,
                ctx=65536,
                modes=['default', 'off', 'on'],
            ),
            'Qwen/Qwen-Image-2.1-PE-T2I': _row(
                'Qwen/Qwen-Image-2.1-PE-T2I',
                routes=['text', 'prompt_enhance'],
                npu=10.0,
                ctx=8192,
                modes=['default'],
            ),
            'black-forest-labs/flux-3-image-klein': _row(
                'black-forest-labs/flux-3-image-klein',
                routes=['image_generate'],
                npu=22.0,
                ctx=0,
                modes=['default'],
            ),
        }
        def_cat, def_lst = _make_def_cat(def_models_map)

        class FakeGwDef:
            base_url = 'http://127.0.0.1:8767'
            def catalog(self): return def_cat
            def models(self): return def_lst
            def health(self): return {'ok': True, 'active': False, 'queued': 0, 'uncertain': False, 'phase': 'idle'}

        # 1. Explicit manage_default_model sets Qwen4 and clamps medium -> low
        dm_res = svc.manage_default_model(
            model_id='orcarouter/Qwen4-35B-A3B-Uncensored',
            client=FakeGwDef(),
            profile_path=def_prof,
            config_path=def_cfg,
        )
        self.assertTrue(dm_res['ok'], dm_res)
        self.assertEqual(dm_res['default_model'], 'orcarouter/Qwen4-35B-A3B-Uncensored')
        self.assertTrue(dm_res['remember_last_chat_model'])
        self.assertIn('default: orcarouter/Qwen4-35B-A3B-Uncensored', def_cfg.read_text(encoding='utf-8'))
        self.assertIn('reasoning_effort: low', def_cfg.read_text(encoding='utf-8'))

        # 2. Rejects image model and prompt_enhance model as default chat model
        bad_img = svc.manage_default_model(
            model_id='black-forest-labs/flux-3-image-klein',
            client=FakeGwDef(),
            profile_path=def_prof,
            config_path=def_cfg,
        )
        self.assertFalse(bad_img['ok'])
        bad_pe = svc.manage_default_model(
            model_id='Qwen/Qwen-Image-2.1-PE-T2I',
            client=FakeGwDef(),
            profile_path=def_prof,
            config_path=def_cfg,
        )
        self.assertFalse(bad_pe['ok'])

        # 3. Middleware remembers last switched chat model ONLY for primary chat sessions
        reg_def = dr.DynamicRegistry(def_cat, def_lst)
        pstore_def = svc.ModelProfileStore(def_prof)
        mw.rewrite_tiiny_request(
            {'model': 'Qwen/Qwen3-Coder-Next', 'messages': [{'role': 'user', 'content': 'hi'}]},
            model='Qwen/Qwen3-Coder-Next',
            base_url='http://127.0.0.1:8767/v1',
            session_id='local-primary-1',
            profile_store=pstore_def,
            registry=reg_def,
            config_path=def_cfg,
        )
        self.assertEqual(svc.read_default_model_from_config(def_cfg), 'Qwen/Qwen3-Coder-Next')

        # Subagent MUST NOT overwrite default model
        mw.rewrite_tiiny_request(
            {'model': 'Qwen/Qwen3.5-9B-Turbo', 'messages': [{'role': 'user', 'content': 'sub'}]},
            model='Qwen/Qwen3.5-9B-Turbo',
            base_url='http://127.0.0.1:8767/v1',
            session_id='20261218_sub_1',
            profile_store=pstore_def,
            registry=reg_def,
            config_path=def_cfg,
        )
        self.assertEqual(svc.read_default_model_from_config(def_cfg), 'Qwen/Qwen3-Coder-Next')

        # PE-T2I MUST NOT overwrite default model even if called directly
        mw.rewrite_tiiny_request(
            {'model': 'Qwen/Qwen-Image-2.1-PE-T2I', 'messages': [{'role': 'user', 'content': 'expand'}]},
            model='Qwen/Qwen-Image-2.1-PE-T2I',
            base_url='http://127.0.0.1:8767/v1',
            session_id='local-primary-1',
            profile_store=pstore_def,
            registry=reg_def,
            config_path=def_cfg,
        )
        self.assertEqual(svc.read_default_model_from_config(def_cfg), 'Qwen/Qwen3-Coder-Next')

        # Reserved auxiliary model MUST NOT overwrite model.default or agent.reasoning_effort
        # even when Hermes background_review shares the parent's primary `local-...` session_id!
        pstore_def.set_auxiliary_settings(enabled=True, model='Qwen/Qwen3.5-9B-Turbo', keep_resident=True)
        svc.set_default_reasoning_effort_in_config(def_cfg, 'low', registry=reg_def)
        mw.rewrite_tiiny_request(
            {
                'model': 'Qwen/Qwen3.5-9B-Turbo',
                'reasoning_effort': 'none',
                'messages': [{'role': 'user', 'content': 'background review'}],
            },
            model='Qwen/Qwen3.5-9B-Turbo',
            base_url='http://127.0.0.1:8767/v1',
            session_id='local-primary-1',
            profile_store=pstore_def,
            registry=reg_def,
            config_path=def_cfg,
        )
        self.assertEqual(svc.read_default_model_from_config(def_cfg), 'Qwen/Qwen3-Coder-Next')
        self.assertEqual(svc.read_default_reasoning_effort_from_config(def_cfg), 'low')
        pstore_def.set_auxiliary_settings(enabled=False)

        # Disabling remember_last_chat_model pins default model even on primary switch
        svc.manage_default_model(remember_last_chat_model=False, profile_path=def_prof, config_path=def_cfg)
        mw.rewrite_tiiny_request(
            {'model': 'Qwen/Qwen3.6-35B-A3B-Turbo', 'messages': [{'role': 'user', 'content': 'hi'}]},
            model='Qwen/Qwen3.6-35B-A3B-Turbo',
            base_url='http://127.0.0.1:8767/v1',
            session_id='local-primary-1',
            profile_store=pstore_def,
            registry=reg_def,
            config_path=def_cfg,
        )
        self.assertEqual(svc.read_default_model_from_config(def_cfg), 'Qwen/Qwen3-Coder-Next')

        # 4. Two-read confirmed auto-heal when default model is deleted from device
        after_del_map = {k: v for k, v in def_models_map.items() if k != 'Qwen/Qwen3-Coder-Next'}
        cat_after_del, lst_after_del = _make_def_cat(after_del_map)
        reg_del1 = dr.DynamicRegistry(cat_after_del, lst_after_del)
        reg_del2 = dr.DynamicRegistry(cat_after_del, lst_after_del)
        heal_res = svc.sync_tiiny_model_capabilities_to_config(
            def_cfg,
            reg_del1,
            base_url='http://127.0.0.1:8767/v1',
            dry_run=False,
            confirm_registry=reg_del2,
        )
        self.assertTrue(heal_res['ok'], heal_res)
        self.assertTrue(heal_res['modified'])
        self.assertIsNotNone(heal_res.get('healed_default_model'))
        self.assertEqual(heal_res['healed_default_model']['old'], 'Qwen/Qwen3-Coder-Next')
        self.assertEqual(svc.read_default_model_from_config(def_cfg), heal_res['healed_default_model']['new'])
        self.assertNotEqual(svc.read_default_model_from_config(def_cfg), 'Qwen/Qwen3-Coder-Next')

        # 5. CLI parser + format_help + Dashboard UI assertions for Default Chat Model
        ns_def = cli_p.parse_args(['default', 'orcarouter/Qwen4-35B-A3B-Uncensored', '--remember', 'on', '--json'])
        self.assertEqual(ns_def.tiiny_action, 'default')
        self.assertEqual(ns_def.default_model_id, 'orcarouter/Qwen4-35B-A3B-Uncensored')
        self.assertEqual(ns_def.remember_mode, 'on')
        self.assertIn('default', cli_p.format_help())
        self.assertIn('/default-model', dash_js2)
        self.assertIn('Default Chat Model', dash_js2)
        self.assertIn('Set as Default', dash_js2)
        self.assertIn('Remember Last Chat', dash_js2)

    def test_18_v2_native_webapp_desktop_plugin_and_dashboard_retirement(self) -> None:
        # 1. Native WebApp/Desktop plugin.js lives in standalone webapp_plugin/ (never triggers opt-in marker!)
        dp_src = (RELEASE_ROOT / 'webapp_plugin' / 'tiiny-integration' / 'plugin.js').read_text(encoding='utf-8')
        self.assertFalse((RELEASE_ROOT / 'plugins' / 'tiiny-integration' / 'desktop').exists())
        for token in (
            "from '@hermes/plugin-sdk'",
            "from 'react'",
            "from 'react/jsx-runtime'",
            'ROUTES_AREA',
            'SIDEBAR_NAV_AREA',
            'STATUSBAR_AREAS',
            'PALETTE_AREA',
            'Switch',
            'Default Chat Model',
            'Set as Default',
            'Remember Last Chat',
            '/default-model',
            '/limits',
            '/timeouts',
            'defaultEnabled: true',
        ):
            self.assertIn(token, dp_src)
        for forbidden in ('eval(', 'new Function(', '<script', 'window.hermesDesktop', '[data-slot', '[data-sidebar'):
            self.assertNotIn(forbidden, dp_src)

        # 2. _disable_deprecated_dashboard_unit retires leftover v1.0.0 hermes-dashboard.service cleanly
        fake_home = self.tmp / 'v2-retire-home'
        unit_dir = fake_home / '.config' / 'systemd' / 'user'
        unit_dir.mkdir(parents=True, exist_ok=True)
        old_unit = unit_dir / 'hermes-dashboard.service'
        old_unit.write_text('[Unit]\nDescription=Hermes Agent Web Dashboard (Tiiny Lab UI)\n[Service]\nExecStart=/bin/hermes dashboard\n', encoding='utf-8')
        calls: list[list[str]] = []
        with mock.patch.object(Path, 'home', return_value=fake_home), \
             mock.patch.object(hermes_mgr, 'service_is_active', return_value=True), \
             mock.patch.object(hermes_mgr, '_systemctl_user', side_effect=lambda args: (calls.append(list(args)), (0, '', ''))[1]):
            retired = hermes_mgr._disable_deprecated_dashboard_unit(lambda _m: None)
        self.assertTrue(retired)
        self.assertFalse(old_unit.exists())
        self.assertIn(['disable', '--now', 'hermes-dashboard.service'], calls)

        # 3. README documents v2.0.0 unified WebApp, User Guide manual, and no retired v1.0.0 links
        readme = (RELEASE_ROOT / 'README.md').read_text(encoding='utf-8')
        self.assertIn('v2.0.0', readme)
        self.assertIn('docs/USER_GUIDE.md', readme)
        self.assertNotIn('v1.0.0', readme)
        self.assertTrue((RELEASE_ROOT / 'docs/USER_GUIDE.md').is_file())
        self.assertIn('Tiiny Lab', readme)
        self.assertIn('Auxiliary KV-Cache Shield', readme)
        self.assertIn('tiiny_delegate', readme)
        self.assertIn('Live Delegation Monitor', readme)

        # 4. Live NPU hardware telemetry in portable_gateway.py strips serial number `sn` & computes mem_percent
        import importlib.util
        gw_spec = importlib.util.spec_from_file_location('pgw_v2_test', str(RELEASE_ROOT / 'gateway' / 'portable_gateway.py'))
        assert gw_spec is not None and gw_spec.loader is not None
        pgw_mod = importlib.util.module_from_spec(gw_spec)
        gw_spec.loader.exec_module(pgw_mod)
        rt_hw = pgw_mod.GatewayRuntime(
            device_url='http://127.0.0.1:9',
            api_key='k',
            client_keys=set(),
            state_dir=self.tmp / 'gw-hw-state',
            profile_path=self.tmp / 'gw-hw-prof.json',
        )
        fake_npu = {
            'hm_smi_available': True,
            'devices': [{'device_id': 0, 'util_percent': 87.5, 'mem_used_mb': 24512.0, 'mem_total_mb': 49024.0, 'model': 'LQ50-48GB', 'sn': 'SECRET_SERIAL_999'}],
            'cpu': {'total_percent': 19.0},
            'memory': {'usage_percent': 31.2},
            'npu': {'status': 'ready'},
        }
        with mock.patch.object(rt_hw, 'upstream_json', return_value=(200, fake_npu)):
            hw = rt_hw.fetch_hardware_telemetry()
        self.assertIsNotNone(hw)
        self.assertEqual(hw['util_percent'], 87.5)
        self.assertEqual(hw['mem_percent'], 50.0)
        self.assertEqual(hw['cpu_percent'], 19.0)
        self.assertNotIn('sn', hw)
        self.assertNotIn('SECRET_SERIAL_999', json.dumps(hw))

        # 5. Auxiliary Model KV-Cache Protection + Smart Fit-Guard + Unload-After + Single-Model auto-pause + stable prompt
        sys.path.insert(0, str(RELEASE_ROOT / 'plugins'))
        try:
            import importlib
            svc = importlib.import_module('tiiny-integration.service')
            mw = importlib.import_module('tiiny-integration.llm_middleware')
            dr = importlib.import_module('tiiny-integration.core.dynamic_registry')
            ps = importlib.import_module('tiiny-integration.prompt_section')
            ti_init = importlib.import_module('tiiny-integration')
        finally:
            if str(RELEASE_ROOT / 'plugins') in sys.path:
                sys.path.remove(str(RELEASE_ROOT / 'plugins'))

        aux_home = self.tmp / 'aux-test-home'
        aux_home.mkdir(parents=True, exist_ok=True)
        aux_cfg = aux_home / 'config.yaml'
        aux_cfg.write_text(
            'model:\n'
            '  provider: custom\n'
            '  base_url: http://127.0.0.1:8767/v1\n'
            '  default: orcarouter/Qwen4-35B-A3B-Uncensored\n'
            'auxiliary:\n'
            '  vision:\n'
            '    provider: openai\n'
            '    model: gpt-4o\n',
            encoding='utf-8',
        )
        aux_prof = aux_home / 'tiiny-model-profiles.json'

        def _arow(mid: str, npu: float, resident: bool, modes: dict | None = None) -> dict:
            resolved = modes or {'default': {'wire_fields': {}}, 'off': {'wire_fields': {}}}
            return {
                'model': mid, 'schema': 1, 'installed_ready': True, 'status': 'running' if resident else 'downloaded',
                'resident': resident, 'routes': ['text', 'tool_use'], 'npu_usage': npu,
                'declared_input_limit': 131072, 'declared_context_window': 131072,
                'thinking': {'resolved_modes': resolved},
                'execution_authorized': False, 'requires_fresh_admission': True, 'revision': 'b' * 64,
            }

        q4_modes = {
            'default': {'wire_fields': {}},
            'off': {'wire_fields': {'chat_template_kwargs': {'enable_thinking': False}}},
            'on': {'wire_fields': {'chat_template_kwargs': {'enable_thinking': True}}},
            'level:low': {'wire_fields': {'reasoning_effort': 'low'}},
            'level:high': {'wire_fields': {'reasoning_effort': 'high'}},
            'level:xhigh': {'wire_fields': {'reasoning_effort': 'xhigh'}},
        }
        q35_modes = {
            'default': {'wire_fields': {}},
            'off': {'wire_fields': {'chat_template_kwargs': {'enable_thinking': False}}},
            'on': {'wire_fields': {'chat_template_kwargs': {'enable_thinking': True}}},
        }
        amap = {
            'orcarouter/Qwen4-35B-A3B-Uncensored': _arow('orcarouter/Qwen4-35B-A3B-Uncensored', 48.0, True, q4_modes),
            'Qwen/Qwen3.5-9B-Turbo': _arow('Qwen/Qwen3.5-9B-Turbo', 24.0, False, q35_modes),
            'Qwen/Qwen3-Coder-Next': _arow('Qwen/Qwen3-Coder-Next', 94.0, False),
        }
        acat = {
            'schema': 1,
            'installed': [{'id': k, 'model_id': k, 'status': v['status'], 'resident': v['resident'], 'npu_usage': v['npu_usage'], 'routes': v['routes']} for k, v in amap.items()],
            'tiiny_capabilities': {'schema': 1, 'source': 'live_management', 'execution_authorized': False, 'requires_fresh_admission': True, 'revision': 'b' * 64, 'models': amap},
        }
        alst = {'object': 'list', 'data': [{'id': k, 'status': 'downloaded'} for k in amap]}

        class FakeGwAux:
            base_url = 'http://127.0.0.1:8767'
            def catalog(self): return acat
            def models(self): return alst
            def health(self): return {'ok': True, 'active': False, 'queued': 0, 'uncertain': False, 'phase': 'idle'}

        # Enable auxiliary -> auto-picks lightest Qwen3.5-9B-Turbo with lowest reasoning ('none') and preserves vision!
        ares = svc.manage_auxiliary_model(enabled=True, keep_resident=False, client=FakeGwAux(), profile_path=aux_prof, config_path=aux_cfg)
        self.assertTrue(ares['ok'], ares)
        self.assertEqual(ares['model'], 'Qwen/Qwen3.5-9B-Turbo')
        self.assertEqual(ares['reasoning_effort'], 'none')
        self.assertFalse(ares['keep_resident'])
        cfg_txt = aux_cfg.read_text(encoding='utf-8')
        self.assertIn('approval:', cfg_txt)
        self.assertIn('compression:', cfg_txt)
        self.assertIn('background_review:', cfg_txt)
        self.assertIn('defer: auto', cfg_txt)
        self.assertIn('model: Qwen/Qwen3.5-9B-Turbo', cfg_txt)
        self.assertIn('reasoning_effort: none', cfg_txt)
        self.assertIn('model: gpt-4o', cfg_txt)  # vision untouched!

        # Auxiliary reasoning can be explicitly switched to 'on' -> normalized to 'low' for toggle-only model
        ares_on = svc.manage_auxiliary_model(reasoning_effort='on', client=FakeGwAux(), profile_path=aux_prof, config_path=aux_cfg)
        self.assertTrue(ares_on['ok'], ares_on)
        self.assertEqual(ares_on['reasoning_effort'], 'low')
        self.assertIn('reasoning_effort: low', aux_cfg.read_text(encoding='utf-8'))

        # Default reasoning + Remember Reasoning (ON by default): manual set, auto-remember, and pin when OFF
        dres = svc.manage_default_model(reasoning_effort='high', client=FakeGwAux(), profile_path=aux_prof, config_path=aux_cfg)
        self.assertTrue(dres['ok'], dres)
        self.assertEqual(dres['default_reasoning_effort'], 'high')
        self.assertTrue(dres['remember_reasoning_effort'])

        # Primary chat call on Qwen4 with reasoning_effort='xhigh' updates agent.reasoning_effort when Remember Reasoning is ON
        reg_48 = dr.DynamicRegistry(acat, alst)
        pstore_aux = svc.ModelProfileStore(aux_prof)
        mw.rewrite_tiiny_request(
            {'model': 'orcarouter/Qwen4-35B-A3B-Uncensored', 'reasoning_effort': 'xhigh', 'messages': [{'role': 'user', 'content': 'hi'}]},
            model='orcarouter/Qwen4-35B-A3B-Uncensored',
            base_url='http://127.0.0.1:8767/v1',
            session_id='local-chat-1',
            profile_store=pstore_aux,
            registry=reg_48,
            config_path=aux_cfg,
        )
        self.assertEqual(svc.read_default_reasoning_effort_from_config(aux_cfg), 'xhigh')

        # Non-thinking model (Qwen3-Coder-Next) in primary chat does NOT overwrite saved reasoning_effort!
        mw.rewrite_tiiny_request(
            {'model': 'Qwen/Qwen3-Coder-Next', 'reasoning_effort': 'none', 'messages': [{'role': 'user', 'content': 'code'}]},
            model='Qwen/Qwen3-Coder-Next',
            base_url='http://127.0.0.1:8767/v1',
            session_id='local-chat-2',
            profile_store=pstore_aux,
            registry=reg_48,
            config_path=aux_cfg,
        )
        self.assertEqual(svc.read_default_reasoning_effort_from_config(aux_cfg), 'xhigh')

        # Turning Remember Reasoning OFF pins agent.reasoning_effort even if a chat sends 'low'
        svc.manage_default_model(remember_reasoning_effort=False, client=FakeGwAux(), profile_path=aux_prof, config_path=aux_cfg)
        mw.rewrite_tiiny_request(
            {'model': 'orcarouter/Qwen4-35B-A3B-Uncensored', 'reasoning_effort': 'low', 'messages': [{'role': 'user', 'content': 'hi'}]},
            model='orcarouter/Qwen4-35B-A3B-Uncensored',
            base_url='http://127.0.0.1:8767/v1',
            session_id='local-chat-3',
            profile_store=pstore_aux,
            registry=reg_48,
            config_path=aux_cfg,
        )
        self.assertEqual(svc.read_default_reasoning_effort_from_config(aux_cfg), 'xhigh')
        # Restore default model back to Qwen4 for remaining assertions
        svc.manage_default_model(model_id='orcarouter/Qwen4-35B-A3B-Uncensored', client=FakeGwAux(), profile_path=aux_prof, config_path=aux_cfg)

        # Middleware: Qwen4 (48%) + Qwen3.5 (24%) = 72% <= 95% + keep_resident=False -> attaches X-Tiiny-Unload-After: 1!
        rw_unload = mw.rewrite_tiiny_request(
            {'model': 'Qwen/Qwen3.5-9B-Turbo', 'messages': [{'role': 'user', 'content': 'approve'}]},
            model='Qwen/Qwen3.5-9B-Turbo',
            base_url='http://127.0.0.1:8767/v1',
            session_id='',
            profile_store=pstore_aux,
            registry=reg_48,
            config_path=aux_cfg,
        )
        self.assertIsNotNone(rw_unload)
        self.assertEqual(rw_unload['request']['model'], 'Qwen/Qwen3.5-9B-Turbo')
        self.assertEqual(rw_unload['request']['extra_headers'].get('X-Tiiny-Unload-After'), '1')

        # Smart Fit-Guard: when Qwen3-Coder-Next (94%) is resident -> 94% + 24% > 95% -> rewrites to Qwen3-Coder-Next (NO eviction!)
        amap_94 = {
            'orcarouter/Qwen4-35B-A3B-Uncensored': _arow('orcarouter/Qwen4-35B-A3B-Uncensored', 48.0, False),
            'Qwen/Qwen3.5-9B-Turbo': _arow('Qwen/Qwen3.5-9B-Turbo', 24.0, False),
            'Qwen/Qwen3-Coder-Next': _arow('Qwen/Qwen3-Coder-Next', 94.0, True),
        }
        acat_94 = {
            'schema': 1,
            'installed': [{'id': k, 'model_id': k, 'status': v['status'], 'resident': v['resident'], 'npu_usage': v['npu_usage'], 'routes': v['routes']} for k, v in amap_94.items()],
            'tiiny_capabilities': {'schema': 1, 'source': 'live_management', 'execution_authorized': False, 'requires_fresh_admission': True, 'revision': 'c' * 64, 'models': amap_94},
        }
        reg_94 = dr.DynamicRegistry(acat_94, alst)
        rw_guard = mw.rewrite_tiiny_request(
            {'model': 'Qwen/Qwen3.5-9B-Turbo', 'messages': [{'role': 'user', 'content': 'approve'}]},
            model='Qwen/Qwen3.5-9B-Turbo',
            base_url='http://127.0.0.1:8767/v1',
            session_id='',
            profile_store=pstore_aux,
            registry=reg_94,
            config_path=aux_cfg,
        )
        self.assertIsNotNone(rw_guard)
        self.assertEqual(rw_guard['request']['model'], 'Qwen/Qwen3-Coder-Next')
        self.assertIn('smart_fit_guard', rw_guard['reason'])

        # Switching to single_model auto-clears Tiiny auxiliary slots (preserving vision!); returning to multi_fit restores them!
        svc.manage_residency_mode(mode='single_model', profile_path=aux_prof, config_path=aux_cfg, client=FakeGwAux())
        cfg_sm = aux_cfg.read_text(encoding='utf-8')
        self.assertNotIn('approval:', cfg_sm)
        self.assertIn('model: gpt-4o', cfg_sm)
        svc.manage_residency_mode(mode='multi_fit', profile_path=aux_prof, config_path=aux_cfg, client=FakeGwAux())
        self.assertIn('approval:', aux_cfg.read_text(encoding='utf-8'))

        # Stable prompt_section: no volatile `(idle)`/`(chat)` phase text, includes KV-Cache Hygiene rule
        p_txt = ps.build_tiiny_prompt_section(
            status_fn=lambda: {'ok': True, 'residency_mode': 'multi_fit', 'resident_models': ['orcarouter/Qwen4-35B-A3B-Uncensored'], 'gateway_health': {'version': '0.8.4', 'phase': 'chat', 'resident_allocated_percent': 48, 'npu_limit_percent': 95, 'available_headroom_percent': 47}},
            models_fn=lambda: {'ok': True, 'models': []},
            docker_ready=True,
        )
        self.assertNotIn('(chat)', p_txt)
        self.assertIn('KV-Cache Hygiene', p_txt)

        # CLI parser + WebApp plugin.js assertions for live NPU pill, multi-line Tooltip, and Auxiliary Model UI
        import argparse
        ap = argparse.ArgumentParser(prog='hermes tiiny')
        ti_init._setup_cli(ap)
        ns_aux = ap.parse_args(['auxiliary', 'Qwen/Qwen3.5-9B-Turbo', '--enable', '--keep-resident', 'off', '--reasoning', 'off', '--json'])
        self.assertEqual(ns_aux.tiiny_action, 'auxiliary')
        self.assertEqual(ns_aux.aux_model_id, 'Qwen/Qwen3.5-9B-Turbo')
        self.assertEqual(ns_aux.aux_keep_resident, 'off')
        self.assertEqual(ns_aux.aux_reasoning_effort, 'off')
        ns_def = ap.parse_args(['default', '--reasoning', 'high', '--remember-reasoning', 'off', '--json'])
        self.assertEqual(ns_def.tiiny_action, 'default')
        self.assertEqual(ns_def.default_reasoning_effort, 'high')
        self.assertEqual(ns_def.remember_reasoning_mode, 'off')
        self.assertIn('auxiliary', ap.format_help())
        # Smart Delegation: explicit role descriptions + prompt rule (length stays within Hermes cap)
        from installer import hermes_mgr as _hm
        rows = [
            {'id': 'Qwen/Qwen3.5-9B-Turbo', 'npu': 24.0, 'resident': False},
            {'id': 'Qwen/Qwen3.6-35B-A3B-Turbo', 'npu': 49.0, 'resident': False},
            {'id': 'Qwen/Qwen3-Coder-Next', 'npu': 94.0, 'resident': False},
            {'id': 'RecursiveSI/flint', 'npu': 52.0, 'resident': False},
        ]
        dopts = {o['name']: o for o in _hm._build_dynamic_delegation_options(rows)}
        self.assertIn('Never use for code review', dopts['fast']['description'])
        self.assertIn('independent code audit', dopts['deep_coding']['description'])
        self.assertIn('wait for its result', dopts['coding']['description'])
        full_prompt = ps.build_tiiny_prompt_section(
            status_fn=lambda: {'ok': True, 'residency_mode': 'multi_fit', 'resident_models': [], 'gateway_health': {'version': '0.8.4'}},
            models_fn=lambda: {'ok': True, 'models': []},
            docker_ready=True,
        )
        self.assertIn('tiiny_delegate', full_prompt)
        self.assertIn('forbids self-delegation', full_prompt)
        self.assertLessEqual(len(full_prompt), 3200)
        for tok in ('TooltipContent', 'Auxiliary Service Model', 'Keep Auxiliary Resident', 'Auxiliary Reasoning', 'Default Reasoning', 'Remember Reasoning', '/auxiliary', 'NPU Load:', 'NPU RAM:'):
            self.assertIn(tok, dp_src)

    def test_19_synchronous_tiiny_delegate_guards_and_file_attachments(self) -> None:
        """Verify synchronous `tiiny_delegate`: role routing, no self-delegation, auxiliary protection, file safety."""
        import importlib
        import sys
        pdir = str(RELEASE_ROOT / 'plugins')
        if pdir not in sys.path:
            sys.path.insert(0, pdir)
        svc = importlib.import_module('tiiny-integration.service')

        def _row(mid: str, npu: float, *, reasoning: bool = True, toggle: bool = True, levels: list[str] | None = None):
            resolved = {'default': {'wire_fields': {}}}
            if toggle:
                resolved['off'] = {'wire_fields': {'chat_template_kwargs': {'enable_thinking': False}}}
                resolved['on'] = {'wire_fields': {'chat_template_kwargs': {'enable_thinking': True}}}
            for lv in (levels or []):
                resolved[f'level:{lv}'] = {'wire_fields': {'reasoning_effort': lv}}
            return {
                'model': mid,
                'model_id': mid,
                'schema': 1,
                'status': 'downloaded',
                'installed_ready': True,
                'resident': False,
                'routes': ['text', 'tool_use'],
                'execution_authorized': False,
                'requires_fresh_admission': True,
                'revision': 'a' * 64,
                'npu_usage': npu,
                'supported': ['Reasoning', 'Tool Use'] if reasoning else ['Tool Use'],
                'declared_context_window': 262144,
                'declared_input_limit': 262144,
                'thinking': {
                    'supported': reasoning,
                    'toggleable': toggle,
                    'levels': levels or [],
                    'resolved_modes': resolved,
                },
            }

        amap = {
            'orcarouter/Qwen4-35B-A3B-Uncensored': _row('orcarouter/Qwen4-35B-A3B-Uncensored', 48.0, levels=['low', 'high', 'xhigh']),
            'Qwen/Qwen3.5-9B-Turbo': _row('Qwen/Qwen3.5-9B-Turbo', 24.0),
            'Qwen/Qwen3.6-35B-A3B-Turbo': _row('Qwen/Qwen3.6-35B-A3B-Turbo', 49.0, levels=['low']),
            'Qwen/Qwen3-Coder-Next': _row('Qwen/Qwen3-Coder-Next', 94.0, reasoning=False, toggle=False),
            'RecursiveSI/flint': _row('RecursiveSI/flint', 52.0, toggle=False),
        }
        cat = {
            'schema': 1,
            'installed': [{'id': k, 'model_id': k, 'status': 'downloaded', 'resident': False, 'npu_usage': v['npu_usage'], 'routes': v['routes']} for k, v in amap.items()],
            'tiiny_capabilities': {
                'schema': 1,
                'source': 'live_management',
                'execution_authorized': False,
                'requires_fresh_admission': True,
                'revision': 'd' * 64,
                'models': amap,
            },
        }
        lst = {'object': 'list', 'data': [{'id': k, 'object': 'model'} for k in amap]}

        class FakeGw:
            base_url = 'http://127.0.0.1:8767'
            def catalog(self): return cat
            def models(self): return lst
            def health(self): return {'ok': True, 'active': False, 'queued': 0, 'uncertain': False, 'phase': 'idle'}

        d_cfg = self.tmp / 'delegate_config.yaml'
        d_cfg.write_text(
            'model:\n'
            '  default: orcarouter/Qwen4-35B-A3B-Uncensored\n'
            '  provider: custom\n'
            '  base_url: http://127.0.0.1:8767/v1\n'
            'agent:\n'
            '  reasoning_effort: low\n',
            encoding='utf-8',
        )
        d_prof = self.tmp / 'delegate_profiles.json'
        svc.manage_auxiliary_model(
            enabled=True,
            model_id='Qwen/Qwen3.5-9B-Turbo',
            client=FakeGw(),
            profile_path=d_prof,
            config_path=d_cfg,
        )

        # 1. Self-delegation MUST be blocked with actionable alternatives
        r_self = svc.delegate_tiiny_task(
            task='Review my own code',
            model='orcarouter/Qwen4-35B-A3B-Uncensored',
            caller_model='orcarouter/Qwen4-35B-A3B-Uncensored',
            client=FakeGw(),
            profile_path=d_prof,
            config_path=d_cfg,
        )
        self.assertFalse(r_self['ok'])
        self.assertEqual(r_self['error_code'], 'SELF_DELEGATION_BLOCKED')
        self.assertNotIn('orcarouter/Qwen4-35B-A3B-Uncensored', r_self['alternatives'])
        self.assertNotIn('Qwen/Qwen3.5-9B-Turbo', r_self['alternatives'])

        # 2. Reserved Auxiliary model MUST be blocked
        r_aux = svc.delegate_tiiny_task(
            task='Audit architecture',
            model='Qwen/Qwen3.5-9B-Turbo',
            caller_model='orcarouter/Qwen4-35B-A3B-Uncensored',
            client=FakeGw(),
            profile_path=d_prof,
            config_path=d_cfg,
        )
        self.assertFalse(r_aux['ok'])
        self.assertEqual(r_aux['error_code'], 'AUXILIARY_MODEL_RESERVED')

        # 3. Role routing + safe file attachment + secret file blocking + non-thinking strip + no default overwrite
        good_file = self.tmp / 'app.py'
        good_file.write_text('def bug():\n    return 1 / 0\n', encoding='utf-8')
        secret_file = self.tmp / '.env'
        secret_file.write_text('SECRET_KEY=topsecret\n', encoding='utf-8')

        captured: list[dict] = []

        def fake_post(path, payload, timeout_s):
            captured.append(payload)
            return {
                'choices': [{'message': {'content': 'Fix: check denominator != 0.'}}],
                'usage': {'prompt_tokens': 120, 'completion_tokens': 18},
            }

        r_code = svc.delegate_tiiny_task(
            task='Fix ZeroDivisionError in bug()',
            role='coding',
            context='Fails on startup',
            files=[str(good_file), str(secret_file)],
            reasoning_effort='high',
            caller_model='orcarouter/Qwen4-35B-A3B-Uncensored',
            client=FakeGw(),
            profile_path=d_prof,
            config_path=d_cfg,
            post_fn=fake_post,
        )
        self.assertTrue(r_code['ok'], r_code)
        self.assertEqual(r_code['model_used'], 'Qwen/Qwen3-Coder-Next')
        self.assertEqual(r_code['response'], 'Fix: check denominator != 0.')
        self.assertEqual(len(r_code['files_included']), 1)
        self.assertEqual(r_code['files_skipped'][0]['reason'], 'sensitive_file_blocked')
        # Non-thinking Qwen3-Coder-Next must have stray reasoning_effort stripped
        self.assertNotIn('reasoning_effort', captured[-1])
        self.assertIn('return 1 / 0', captured[-1]['messages'][1]['content'])
        self.assertNotIn('topsecret', captured[-1]['messages'][1]['content'])
        # Caller's saved model.default & reasoning_effort remain untouched
        self.assertEqual(svc.read_default_model_from_config(d_cfg), 'orcarouter/Qwen4-35B-A3B-Uncensored')
        self.assertEqual(svc.read_default_reasoning_effort_from_config(d_cfg), 'low')

        # 4. deep_coding routes to RecursiveSI/flint with 16384 max_tokens; reviewer routes to fast controllable Qwen3.6 with low reasoning
        d_live = self.tmp / 'tiiny-delegate-live.json'
        r_deep = svc.delegate_tiiny_task(
            task='Independent architecture audit',
            role='deep_coding',
            caller_model='orcarouter/Qwen4-35B-A3B-Uncensored',
            client=FakeGw(),
            profile_path=d_prof,
            config_path=d_cfg,
            live_path=d_live,
            post_fn=fake_post,
        )
        self.assertTrue(r_deep['ok'], r_deep)
        self.assertEqual(r_deep['model_used'], 'RecursiveSI/flint')
        self.assertEqual(captured[-1]['max_tokens'], 24576)
        self.assertFalse(r_deep['truncated'])

        # 5. reviewer prefers controllable Qwen3.6-35B-A3B-Turbo (not always-on flint) + default low effort + floor 16384 even if caller passed 6000
        r_rev = svc.delegate_tiiny_task(
            task='Quick code review',
            role='reviewer',
            max_tokens=6000,
            caller_model='orcarouter/Qwen4-35B-A3B-Uncensored',
            client=FakeGw(),
            profile_path=d_prof,
            config_path=d_cfg,
            live_path=d_live,
            post_fn=fake_post,
        )
        self.assertTrue(r_rev['ok'], r_rev)
        self.assertEqual(r_rev['model_used'], 'Qwen/Qwen3.6-35B-A3B-Turbo')
        self.assertEqual(captured[-1].get('reasoning_effort'), 'low')
        self.assertEqual(captured[-1]['max_tokens'], 16384)

        # 6. Auto-continuation when finish_reason == 'length' with empty content -> writes concise final answer!
        trunc_calls = {'n': 0}

        def fake_trunc_then_finish(path, payload, timeout_s):
            trunc_calls['n'] += 1
            if trunc_calls['n'] == 1:
                return {
                    'choices': [{'message': {'content': '', 'reasoning_content': 'A' * 6500}, 'finish_reason': 'length'}],
                    'usage': {'prompt_tokens': 500, 'completion_tokens': 24576},
                }
            return {
                'choices': [{'message': {'content': 'Final concise answer from continuation.'}, 'finish_reason': 'stop'}],
                'usage': {'prompt_tokens': 900, 'completion_tokens': 40},
            }

        r_tr = svc.delegate_tiiny_task(
            task='Deep audit',
            role='deep_coding',
            caller_model='orcarouter/Qwen4-35B-A3B-Uncensored',
            client=FakeGw(),
            profile_path=d_prof,
            config_path=d_cfg,
            live_path=d_live,
            post_fn=fake_trunc_then_finish,
        )
        self.assertTrue(r_tr['ok'])
        self.assertTrue(r_tr['continued_from_reasoning'])
        self.assertFalse(r_tr['truncated'])
        self.assertEqual(r_tr['finish_reason'], 'stop')
        self.assertEqual(r_tr['response'], 'Final concise answer from continuation.')
        self.assertEqual(trunc_calls['n'], 2)

        # 7. Live delegation store & WebApp Live Delegation Monitor markers
        live_snap = svc.get_tiiny_delegate_live(live_path=d_live)
        self.assertTrue(live_snap['ok'])
        self.assertEqual(live_snap['active']['status'], 'completed')
        self.assertGreaterEqual(len(live_snap['history']), 3)
        dp_js = (RELEASE_ROOT / 'webapp_plugin/tiiny-integration/plugin.js').read_text(encoding='utf-8')
        self.assertIn('Live Delegation Monitor', dp_js)
        self.assertIn('/delegate-live', dp_js)

        # 8. System prompt shows compact per-model `think:*` and `[aux]` tags within 3200-char cap
        ps_mod = importlib.import_module('tiiny-integration.prompt_section')
        p_out = ps_mod.build_tiiny_prompt_section(
            status_fn=lambda: {
                'ok': True,
                'residency_mode': 'multi_fit',
                'resident_models': [],
                'auxiliary': {'effective_active': True, 'model': 'Qwen/Qwen3.5-9B-Turbo'},
                'gateway_health': {'version': '0.8.4', 'resident_allocated_percent': 0, 'npu_limit_percent': 95, 'available_headroom_percent': 95},
            },
            models_fn=lambda: {
                'ok': True,
                'models': [
                    {'model_id': 'Qwen/Qwen3.5-9B-Turbo', 'npu_usage': 24.0, 'declared_input_limit': 262144, 'routes': ['text'], 'thinking_modes': ['default', 'off', 'on'], 'supported': ['Reasoning']},
                    {'model_id': 'orcarouter/Qwen4-35B-A3B-Uncensored', 'npu_usage': 48.0, 'declared_input_limit': 262144, 'routes': ['text'], 'thinking_modes': ['default', 'off', 'on', 'level:low', 'level:high', 'level:xhigh'], 'supported': ['Reasoning']},
                    {'model_id': 'RecursiveSI/flint', 'npu_usage': 52.0, 'declared_input_limit': 262144, 'routes': ['text'], 'thinking_modes': ['default', 'on'], 'supported': ['Reasoning']},
                    {'model_id': 'Qwen/Qwen3-Coder-Next', 'npu_usage': 94.0, 'declared_input_limit': 131072, 'routes': ['text'], 'thinking_modes': ['default', 'off'], 'supported': ['Tool Use']},
                ],
            },
            docker_ready=True,
        )
        self.assertIn('think:off|on) [aux]', p_out)
        self.assertIn('think:off|low|high|xhigh', p_out)
        self.assertIn('think:always', p_out)
        self.assertIn('think:none', p_out)
        self.assertLessEqual(len(p_out), 3200)

        # 9. Zero-false-positive verbatim loop guard + no hidden sampling overrides + Stop & Clear History
        self.assertIsNone(svc._detect_stream_degeneration('Short normal text ✓ ✓'))
        # Legitimate deep reasoning with many checkmarks MUST NOT trigger false positive!
        normal_checks = 'Analyzing regex tokens:\n' + ''.join(f'- token_{i} literal check ✓\n' for i in range(180))
        self.assertIsNone(svc._detect_stream_degeneration(normal_checks))
        # No hidden repetition_penalty/presence_penalty injected when model has no saved profile
        self.assertNotIn('repetition_penalty', captured[-1])
        self.assertNotIn('presence_penalty', captured[-1])
        # True verbatim infinite loop (>=120 chars repeated 6+ times) IS caught
        loop_chunk = 'This exact sentence is stuck in an infinite verbatim generation loop without making any forward progress at all in code. '
        verbatim_loop = 'Real bug #1: arc sign inverted.\n' + ('x' * 1600) + (loop_chunk * 8)
        self.assertEqual(svc._detect_stream_degeneration(verbatim_loop), 'verbatim_infinite_loop')

        def fake_loop_post(path, payload, timeout_s):
            return {
                'choices': [{'message': {'content': verbatim_loop}, 'finish_reason': 'stop'}],
                'usage': {'prompt_tokens': 300, 'completion_tokens': 4000},
            }

        r_loop = svc.delegate_tiiny_task(
            task='Audit code',
            role='deep_coding',
            caller_model='orcarouter/Qwen4-35B-A3B-Uncensored',
            client=FakeGw(),
            profile_path=d_prof,
            config_path=d_cfg,
            live_path=d_live,
            post_fn=fake_loop_post,
        )
        self.assertTrue(r_loop['ok'])
        self.assertEqual(r_loop['finish_reason'], 'anti_loop_guard')
        self.assertEqual(r_loop['stopped_reason'], 'verbatim_infinite_loop')
        self.assertIn('Real bug #1', r_loop['response'])
        self.assertIn('[stopped by anti-loop guard]', r_loop['response'])

        # User Stop Delegation request returns partial findings cleanly with stopped_by_user=True
        def fake_cancel_post(path, payload, timeout_s):
            svc.request_cancel_tiiny_delegate(live_path=d_live)
            return {
                'choices': [{'message': {'content': 'Partial finding before user stop.'}, 'finish_reason': None}],
                'usage': {'prompt_tokens': 200, 'completion_tokens': 80},
            }

        r_stop = svc.delegate_tiiny_task(
            task='Audit code',
            role='reviewer',
            caller_model='orcarouter/Qwen4-35B-A3B-Uncensored',
            client=FakeGw(),
            profile_path=d_prof,
            config_path=d_cfg,
            live_path=d_live,
            post_fn=fake_cancel_post,
        )
        self.assertTrue(r_stop['ok'])
        self.assertTrue(r_stop['stopped_by_user'])
        self.assertEqual(r_stop['finish_reason'], 'stopped_by_user')
        self.assertIn('Partial finding before user stop.', r_stop['response'])

        # Clear History resets idle buffer cleanly
        clr = svc.clear_tiiny_delegate_history(live_path=d_live)
        self.assertTrue(clr['ok'])
        snap_after_clr = svc.get_tiiny_delegate_live(live_path=d_live)
        self.assertIsNone(snap_after_clr['active'])
        self.assertEqual(snap_after_clr['history'], [])
        self.assertIn('Stop Delegation', dp_js)
        self.assertIn('/delegate-live/stop', dp_js)
        self.assertIn('Clear History', dp_js)
        self.assertIn('/delegate-live/clear', dp_js)
        self.assertIn('Specialist Tools Mode', dp_js)
        self.assertIn('/delegate-mode', dp_js)
        self.assertIn('Specialist Tool Activity', dp_js)

        # 10. Dynamic context-window budget scaling for small models (e.g. 16K context)
        class _SmallRec:
            declared_input_limit = 16384
            declared_context_window = 16384
        sb = svc._compute_delegate_budgets(_SmallRec(), is_reasoning_model=True)
        self.assertLessEqual(sb['max_total_files'], 30000)
        self.assertEqual(sb['max_output_cap'], 4096)
        self.assertEqual(sb['default_max_tokens'], 4096)

        # 11. Specialist Tools Mode persistence + full_agent multi-step tool loop with audit trail & sandbox
        self.assertEqual(svc.manage_delegate_tools_mode(profile_path=d_prof)['delegate_tools_mode'], 'consult_only')
        self.assertFalse(svc.manage_delegate_tools_mode(mode='invalid', profile_path=d_prof)['ok'])
        self.assertEqual(svc.manage_delegate_tools_mode(mode='full_agent', profile_path=d_prof)['delegate_tools_mode'], 'full_agent')

        proj_dir = self.tmp / 'specialist_proj'
        proj_dir.mkdir(parents=True, exist_ok=True)
        bug_py = proj_dir / 'calc.py'
        bug_py.write_text('def add(a, b):\n    return a - b\n', encoding='utf-8')
        outside_file = self.tmp / 'outside.txt'
        outside_file.write_text('untouched\n', encoding='utf-8')

        agent_turn = {'n': 0}

        def fake_agent_post(path, payload, timeout_s):
            agent_turn['n'] += 1
            if agent_turn['n'] == 1:
                # Specialist edits calc.py, attempts blocked write outside project, creates test file, and runs python3 check
                return {
                    'choices': [{
                        'message': {
                            'content': '',
                            'tool_calls': [
                                {'id': 'c1', 'type': 'function', 'function': {'name': 'edit_file', 'arguments': json.dumps({'path': 'calc.py', 'target': 'return a - b', 'replacement': 'return a + b'})}},
                                {'id': 'c2', 'type': 'function', 'function': {'name': 'write_file', 'arguments': json.dumps({'path': str(outside_file), 'content': 'pwned'})}},
                                {'id': 'c3', 'type': 'function', 'function': {'name': 'write_file', 'arguments': json.dumps({'path': 'test_calc.py', 'content': 'import calc\nassert calc.add(2, 3) == 5\n'})}},
                                {'id': 'c4', 'type': 'function', 'function': {'name': 'run_command', 'arguments': json.dumps({'command': 'python3 test_calc.py'})}},
                            ],
                        },
                        'finish_reason': 'tool_calls',
                    }],
                }
            return {
                'choices': [{'message': {'content': 'Fixed calc.add and verified with test_calc.py.'}, 'finish_reason': 'stop'}],
                'usage': {'prompt_tokens': 400, 'completion_tokens': 30},
            }

        r_ag = svc.delegate_tiiny_task(
            task='Fix calc.add and add a test',
            role='coding',
            files=[str(bug_py)],
            working_dir=str(proj_dir),
            caller_model='orcarouter/Qwen4-35B-A3B-Uncensored',
            client=FakeGw(),
            profile_path=d_prof,
            config_path=d_cfg,
            live_path=d_live,
            post_fn=fake_agent_post,
        )
        self.assertTrue(r_ag['ok'], r_ag)
        self.assertEqual(r_ag['tools_mode'], 'full_agent')
        self.assertEqual(r_ag['steps_used'], 2)
        self.assertIn(str(bug_py.resolve()), r_ag['files_modified'])
        self.assertIn(str((proj_dir / 'test_calc.py').resolve()), r_ag['files_created'])
        self.assertEqual(outside_file.read_text(encoding='utf-8'), 'untouched\n')  # sandbox enforced!
        self.assertEqual(r_ag['commands_run'][0]['exit_code'], 0)
        self.assertEqual(bug_py.read_text(encoding='utf-8'), 'def add(a, b):\n    return a + b\n')
        # Reset back to consult_only default
        svc.manage_delegate_tools_mode(mode='consult_only', profile_path=d_prof)

    def test_20_external_busy_live_progress_and_firmware_version(self) -> None:
        """Verify firmware version, external_busy occupants/policy, live_progress, and UI wiring."""
        import importlib.util
        sys.path.insert(0, str(RELEASE_ROOT / 'gateway'))
        import portable_gateway as pg  # type: ignore

        pkg_name = 'tiiny_integration_t20'
        pkg_dir = RELEASE_ROOT / 'plugins' / 'tiiny-integration'
        spec = importlib.util.spec_from_file_location(pkg_name, pkg_dir / '__init__.py', submodule_search_locations=[str(pkg_dir)])
        pkg_mod = importlib.util.module_from_spec(spec)
        sys.modules[pkg_name] = pkg_mod
        svc_spec = importlib.util.spec_from_file_location(f'{pkg_name}.service', pkg_dir / 'service.py')
        svc = importlib.util.module_from_spec(svc_spec)
        sys.modules[f'{pkg_name}.service'] = svc
        svc_spec.loader.exec_module(svc)

        prof = self.tmp / 'ext_busy_profiles.json'
        # Default policy is wait_queue
        r0 = svc.manage_external_busy_policy(profile_path=prof)
        self.assertTrue(r0['ok'])
        self.assertEqual(r0['external_busy_policy'], 'wait_queue')
        r1 = svc.manage_external_busy_policy(policy='notify_fast', profile_path=prof)
        self.assertTrue(r1['ok'])
        self.assertEqual(r1['external_busy_policy'], 'notify_fast')
        self.assertFalse(svc.manage_external_busy_policy(policy='bogus', profile_path=prof)['ok'])
        svc.manage_external_busy_policy(policy='wait_queue', profile_path=prof)

        # Occupants parser extracts active tasks and ignores idle entries
        sample_occ = [
            {
                'app_id': 'API',
                'activate_model': [
                    {
                        'model_name': 'Qwen/Qwen3.5-9B-Turbo',
                        'active_request_count': 1,
                        'active_tasks': [
                            {'task_type': 'API', 'app_id': 'API', 'modality': 'chat', 'started_at': 1700000000.0, 'display_type': 'TiinyApp'}
                        ],
                    },
                    {
                        'model_name': 'Idle/Model',
                        'active_request_count': 0,
                        'active_tasks': [],
                    },
                ],
            }
        ]
        parsed = pg.GatewayRuntime._parse_active_occupants(sample_occ)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]['display_type'], 'TiinyApp')
        self.assertEqual(parsed[0]['model_name'], 'Qwen/Qwen3.5-9B-Turbo')
        self.assertEqual(parsed[0]['modality'], 'chat')

        # Live progress & health_dict contract
        rt = pg.GatewayRuntime(
            device_url='http://127.0.0.1:1',
            api_key='',
            client_keys=set(),
            state_dir=self.tmp / 'gw_state_20',
            profile_path=prof,
        )
        rt.set_live_progress('loading', 'Qwen/Qwen3-Coder-Next', percent=65.4, message='Loading weights')
        self.assertEqual(rt.live_progress['percent'], 65.4)
        self.assertEqual(rt.live_progress['phase'], 'loading')
        # Also verify positional call signature used by ensure_model_loaded / stream helpers
        rt.set_live_progress('loading', 'Qwen/Qwen3-Coder-Next', 0.0, 'Starting model...')
        self.assertEqual(rt.live_progress['percent'], 0.0)
        self.assertEqual(rt.live_progress['message'], 'Starting model...')
        rt.clear_live_progress()
        self.assertIsNone(rt.live_progress)

        # Verify service.py forwards firmware/external_busy/live_progress in gateway_health
        svc_src = (RELEASE_ROOT / 'plugins' / 'tiiny-integration' / 'service.py').read_text(encoding='utf-8')
        self.assertIn("'device_firmware_version': health.get('device_firmware_version')", svc_src)
        self.assertIn("'external_busy': bool(health.get('external_busy'))", svc_src)
        self.assertIn("'live_progress': health.get('live_progress')", svc_src)

        # Verify plugin.js contains firmware header, external busy UI, and live progress indicators
        pjs = (RELEASE_ROOT / 'webapp_plugin' / 'tiiny-integration' / 'plugin.js').read_text(encoding='utf-8')
        self.assertIn('Tiiny AI Pocket LAB', pjs)
        self.assertIn('Tiiny External Busy', pjs)
        self.assertIn('/external-busy-policy', pjs)
        self.assertIn('Rendering image', pjs)
        self.assertIn('Loading model into NPU', pjs)

        # Verify optional Python document tools wiring in Console & Web installers (default OFF)
        cui_src = (RELEASE_ROOT / 'installer' / 'console_ui.py').read_text(encoding='utf-8')
        wui_src = (RELEASE_ROOT / 'installer' / 'web_ui.py').read_text(encoding='utf-8')
        hm_src = (RELEASE_ROOT / 'installer' / 'hermes_mgr.py').read_text(encoding='utf-8')
        self.assertIn('Install lightweight Python document tools: PDF/Word/Excel/PPTX? [y/N]', cui_src)
        self.assertIn('id="chk-doc-tools"', wui_src)
        self.assertNotIn('id="chk-doc-tools" checked', wui_src)
        self.assertIn('install_doc_tools', wui_src)
        self.assertIn('OPTIONAL_DOC_TOOLS_PACKAGES', hm_src)


if __name__ == '__main__':
    unittest.main(verbosity=2)
