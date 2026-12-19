import sys
import unittest
from unittest.mock import Mock, patch

import start_flow
from core.input_ctrl.permissions import require_input_access


class PermissionTests(unittest.TestCase):
    def test_token_levels(self):
        for current, game in [(8192, 8192), (12288, 8192)]:
            with patch('core.input_ctrl.permissions.integrity_level', side_effect=[current, game]):
                self.assertIn(str(game), require_input_access(42))
        with patch('core.input_ctrl.permissions.integrity_level', side_effect=[8192, 12288]):
            with self.assertRaisesRegex(PermissionError, '8192.*12288'):
                require_input_access(42)
        with patch('core.input_ctrl.permissions.integrity_level', side_effect=OSError('denied')):
            with self.assertRaisesRegex(RuntimeError, '无法核对'):
                require_input_access(42)

    def setUp(self):
        self.live = start_flow.Live.__new__(start_flow.Live)
        self.live.check = Mock()
        self.live.window = Mock(pid=42)
        self.live.executor = self.executor = Mock()
        self.executor.keyboard.failed_dispatch_count = 0
        self.live.last_frame = 1
        self.live.now = lambda: 1.05

    @patch('start_flow.require_input_access', side_effect=PermissionError('blocked'))
    def test_block_before_input(self, access):
        for action in ('key', 'move', 'click', 'hold', 'turn'):
            with self.assertRaises(PermissionError):
                self.live.send(dict(action=action))
        access.assert_called_with(42)
        self.executor.keyboard.release_all.assert_called()
        self.executor.execute_command.assert_not_called()
        self.executor.keyboard.key_down.assert_not_called()
        self.executor.mouse.move_absolute_screen.assert_not_called()
        self.executor.mouse.move_relative.assert_not_called()

    @patch('start_flow.require_input_access')
    def test_turn_once_and_stop_on_rejection(self, access):
        move = self.executor.mouse.move_relative
        move.side_effect = [1, 0]
        self.live.send(dict(action='turn', dx=-36))
        move.assert_called_once_with(-36, 0)
        with self.assertRaisesRegex(RuntimeError, '转向输入失败'):
            self.live.send(dict(action='turn', dx=72))
        with self.assertRaises(ValueError):
            self.live.send(dict(action='turn', dx=73))
        self.assertEqual(move.call_count, 2)

    @patch('start_flow.require_input_access')
    def test_cursor_mismatch(self, access):
        self.executor.mouse.norm_to_screen.return_value = (200, 300)
        api = Mock()
        api.GetCursorPos.return_value = (50, 60)
        with patch.dict(sys.modules, win32api=api):
            with self.assertRaisesRegex(RuntimeError, '未到达'):
                self.live.send(dict(action='click', point=(100, 150)))
        self.executor.mouse.mouse_down.assert_not_called()

    @patch('start_flow.require_input_access')
    def test_keyboard_failure_stops_flow(self, access):
        def reject(*args, **kwargs):
            self.executor.keyboard.failed_dispatch_count += 1
            self.executor.keyboard.last_dispatch_error = 'rejected'
            return True, ''

        self.executor.execute_command.side_effect = reject
        with self.assertRaisesRegex(RuntimeError, 'rejected'):
            self.live.send(dict(action='move', direction='W'))
        self.executor.keyboard.release_all.assert_called_once()
