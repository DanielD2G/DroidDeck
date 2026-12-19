import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SESSION = Path(__file__).resolve().parents[1] / 'linuxfs/overlay/usr/local/bin/droiddeck-session'


class SessionPacingTest(unittest.TestCase):
    def client_height(self, **overrides):
        source = SESSION.read_text()
        start = source.index('dd_limit_steam_height()')
        end = source.index('dd_stretch_game_screen()', start)
        script = '''
set -eu
xprop() {
    if [ "$#" = 2 ]; then
        echo "${EXISTING:-}"
    else
        echo "$DISPLAY $*"
        return "${FAIL:-0}"
    fi
}
''' + source[start:end] + 'dd_limit_steam_height'
        env = dict(PATH=os.environ['PATH'], DISPLAY=':0', STEAM_GAME_DISPLAY_0=':1',
                   DD_HEIGHT='1904', DD_STEAM_MAX_HEIGHT='720')
        env.update(overrides)
        return subprocess.run(['bash', '-c', script], env=env, capture_output=True,
                              text=True, check=True, timeout=5).stdout.strip()

    def test_client_only_on_first_display(self):
        self.assertEqual(':0 -root -f GAMESCOPE_STEAM_MAX_HEIGHT 32c -set GAMESCOPE_STEAM_MAX_HEIGHT 720',
                         self.client_height())
        self.assertEqual('', self.client_height(EXISTING='GAMESCOPE_STEAM_MAX_HEIGHT(CARDINAL) = 900'))
        self.assertIn('could not limit', self.client_height(FAIL='1'))

    def test_client_cap_requires_a_smaller_handheld_size(self):
        for value in ('', '0', '719', '0720', '720+1', '1904', '2160', '999999999999999999999'):
            with self.subTest(value=value):
                self.assertEqual('', self.client_height(DD_STEAM_MAX_HEIGHT=value))
        for env in ({'DISPLAY': ''}, {'DD_HEIGHT': ''}, {'DD_DESKTOP': '1'}, {'DD_STEAM_UI': 'desktop'}):
            self.assertEqual('', self.client_height(**env))

    def launch(self, refresh, **overrides):
        source = SESSION.read_text()
        start = source.index('  width=${DD_WIDTH:-1280}')
        end = source.index('\nfi\n\ndd_displays()', start)
        block = source[start:end].replace('/usr/local/bin/droiddeck-pipewire', 'pipewire_stub')
        with tempfile.TemporaryDirectory() as directory:
            env = dict(os.environ, XDG_RUNTIME_DIR=directory, DD_REFRESH=str(refresh),
                       DD_MANGOAPP='0', DD_FPS='0', DROIDDECK_GAME_FRAME_LIMIT='0')
            env.pop('GAMESCOPE_NESTED_REFRESH_FOLLOWS_HOST', None)
            env.update(overrides)
            script = '''
set -u
mode=steam
pipewire_stub() { return 1; }
pipewire_stub start & pipewire_start=$!
run_gamescope() { printf 'ARG:%s\\n' "$@"; printf 'FOLLOW:%s\\n' "${GAMESCOPE_NESTED_REFRESH_FOLLOWS_HOST:-}"; }
''' + block
            result = subprocess.run(['bash', '-c', script], env=env, capture_output=True,
                                    text=True, timeout=5)
            self.assertEqual(0, result.returncode, result.stderr)
            self.follow = [line.removeprefix('FOLLOW:') for line in result.stdout.splitlines()
                           if line.startswith('FOLLOW:')]
            return [line.removeprefix('ARG:') for line in result.stdout.splitlines()
                    if line.startswith('ARG:')]

    def test_display_refresh_sets_the_nested_compositor_rate(self):
        for refresh in (60, 90, 120):
            with self.subTest(refresh=refresh):
                args = self.launch(refresh)
                self.assertEqual(str(refresh), args[args.index('-r') + 1])
                self.assertIn('-e', args)

    def test_gamescope_follows_the_panel_after_the_starting_rate(self):
        self.launch(144)
        self.assertEqual(['1'], self.follow)
        self.launch(0)
        self.assertEqual([''], self.follow)

    def test_retired_cap_variables_do_not_override_the_display_rate(self):
        for performance in ('0', '1'):
            with self.subTest(performance=performance):
                args = self.launch(120, DD_FPS='30', DROIDDECK_GAME_FRAME_LIMIT=performance)
                self.assertEqual('120', args[args.index('-r') + 1])
                self.assertNotIn('--framerate-limit', args)

    def test_retired_cap_cannot_set_the_rate_when_the_display_rate_is_unknown(self):
        args = self.launch(0, DD_FPS='30', DROIDDECK_GAME_FRAME_LIMIT='1')
        self.assertNotIn('-r', args)
        self.assertNotIn('--framerate-limit', args)


if __name__ == '__main__':
    unittest.main()
