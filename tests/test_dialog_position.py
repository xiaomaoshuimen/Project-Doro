"""只用逻辑坐标测试弹窗选位，无需连接真实桌面。"""
import unittest

from PySide6.QtCore import QPoint, QRect, QSize

from ui.dialog_position import dialog_position, settings_positions


class DialogPositionTests(unittest.TestCase):
    def test_settings_beside_pet_at_either_screen_edge(self):
        size = QSize(484, 498)
        for area, pet, panel in (
            (QRect(0, 0, 2560, 1392), QRect(2394, 1214, 166, 166), QRect(2027, 918, 364, 458)),
            (QRect(-1920, 0, 1920, 1080), QRect(-1920, 914, 166, 166), QRect(-1751, 618, 364, 458)),
        ):
            with self.subTest(area=area):
                target, shifted = settings_positions(size, area, pet, panel)
                settings, chat = QRect(target, size), QRect(shifted, panel.size())
                self.assertTrue(area.contains(settings) and area.contains(chat))
                self.assertFalse(chat.intersects(pet) or chat.intersects(settings) or settings.intersects(pet))
                self.assertTrue(settings.intersects(pet.adjusted(-11, 0, 11, 0)))
                self.assertNotEqual(shifted, panel.topLeft())
                # 原生窗口显示完毕再次核对时，布局应保持稳定。
                self.assertEqual(settings_positions(size, area, pet, chat), (target, shifted))

    def test_chat_stays_put_if_already_clear_or_too_little_room(self):
        size = QSize(484, 498)
        for area, pet, panel in (
            (QRect(0, 0, 1200, 720), QRect(530, 554, 166, 166), QRect(163, 258, 364, 458)),
            (QRect(0, 0, 800, 720), QRect(634, 554, 166, 166), QRect(267, 258, 364, 458)),
        ):
            with self.subTest(area=area):
                normal = dialog_position(size, area, [pet, panel], pet)
                self.assertEqual(settings_positions(size, area, pet, panel), (normal, panel.topLeft()))

    def test_nearby_space_beats_a_distant_full_margin(self):
        area = QRect(0, 0, 1366, 728)
        pet = QRect(933, 404, 180, 304)
        panel = QRect(566, 246, 364, 458)
        size = QSize(432, 334)
        box = QRect(dialog_position(size, area, [pet, panel], pet), size)
        # 聊天窗旁只剩 4 像素间隙也放得下，不必绕到聊天窗左侧。
        self.assertEqual(box.topLeft(), QPoint(934, 60))
        self.assertFalse(box.intersects(panel))
        self.assertFalse(box.intersects(pet))

    def test_bottom_right_fallback_stays_aligned_above_pet(self):
        area = QRect(0, 0, 2560, 1392)
        pet = QRect(2394, 1226, 166, 166)
        panel = QRect(2027, 930, 364, 458)
        size = QSize(346, 412)
        box = QRect(dialog_position(size, area, [pet, panel], pet), size)
        self.assertEqual(box.right(), pet.right())
        self.assertLess(box.bottom(), panel.top())
        self.assertTrue(area.contains(box))

    def test_switch_sides_and_align_with_caller_on_negative_monitor(self):
        area = QRect(-1600, -880, 1600, 840)
        size = QSize(330, 410)
        for x in (area.left(), area.right() + 1 - 180):
            with self.subTest(x=x):
                pet = QRect(x, -652, 180, 300)
                box = QRect(dialog_position(size, area, [pet], pet), size)
                self.assertTrue(area.contains(box))
                self.assertEqual(box.top(), pet.top())
                if x == area.left():
                    self.assertEqual(box.left() - pet.right() - 1, 10)
                else:
                    self.assertEqual(pet.left() - box.right() - 1, 10)

    def test_nested_dialog_avoids_all_windows_and_stays_near_parent(self):
        area = QRect(1920, 40, 1600, 860)
        pet = QRect(1950, 554, 180, 320)
        panel = QRect(2133, 412, 364, 458)
        parent = QRect(2507, 412, 330, 410)
        size = QSize(300, 200)
        obstacles = [pet, panel, parent]
        box = QRect(dialog_position(size, area, obstacles, parent), size)
        self.assertTrue(area.contains(box))
        self.assertFalse(any(box.intersects(rect) for rect in obstacles))
        self.assertEqual(box.topLeft(), QPoint(parent.right() + 11, parent.top()))

    def test_move_above_or_below_when_screen_is_narrow(self):
        area = QRect(0, 0, 650, 840)
        size = QSize(260, 220)
        for y in (0, 360):
            with self.subTest(y=y):
                panel = QRect(100, y, 364, 458)
                pet = QRect(470, y + 134, 180, 300)
                box = QRect(dialog_position(size, area, [pet, panel], panel), size)
                self.assertEqual(box.left(), panel.left())
                self.assertEqual(box.top(), panel.bottom() + 11 if not y else y - 230)

    def test_exact_fit_is_preferred_over_covering_a_window(self):
        area = QRect(0, 0, 780, 460)
        size = QSize(240, 310)
        panel = QRect(0, 2, 364, 458)
        pet = QRect(604, 180, 176, 280)
        self.assertEqual(dialog_position(size, area, [pet, panel], panel), QPoint(364, 2))

    def test_when_space_runs_out_protect_pet_then_chat_then_parent(self):
        area = QRect(-4, -3, 16, 11)
        size = QSize(9, 7)
        blocks = [QRect(8, -1, 4, 9), QRect(1, -3, 7, 11), QRect(-4, -1, 5, 9)]

        def covered(x, y):
            box = QRect(QPoint(x, y), size)
            hits = [box.intersected(rect) for rect in blocks]
            return tuple(hit.width() * hit.height() for hit in hits)

        # 穷举小屏幕所有合法位置，校验空间不足时仍使用最小遮挡量。
        choices = [covered(x, y) for x in range(-4, 4) for y in range(-3, 2)]
        self.assertNotIn((0, 0, 0), choices)
        point = dialog_position(size, area, blocks, blocks[-1])
        self.assertTrue(area.contains(QRect(point, size)))
        self.assertEqual(covered(point.x(), point.y()), min(choices))

    def test_oversized_dialog_keeps_origin_and_title_bar_reachable(self):
        area = QRect(-640, 80, 630, 420)
        pet = QRect(-190, 150, 170, 270)
        for size in (QSize(900, 700), QSize(900, 200), QSize(310, 700)):
            with self.subTest(size=size):
                point = dialog_position(size, area, [pet], pet)
                self.assertTrue(area.contains(QRect(point, size.boundedTo(area.size()))))
