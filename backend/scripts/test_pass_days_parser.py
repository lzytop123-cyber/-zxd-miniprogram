"""团购名称 → 连续天数 & 小时数解析测试。"""
from app.services.pass_days_parser import parse_pass_days_from_name
from app.services.deal_mapping_service import guess_reward_from_name, parse_hours_from_name
from app.models import RewardType


def test_parse_nine_month_card():
    assert parse_pass_days_from_name("9月卡") == 270
    assert parse_pass_days_from_name("通坐9个月卡") == 270


def test_parse_bimonthly():
    assert parse_pass_days_from_name("「暑期」双月卡") == 60


def test_parse_days():
    assert parse_pass_days_from_name("90天畅学卡") == 90


def test_guess_nine_month_mapping():
    reward_type, value = guess_reward_from_name("知行岛9月卡")
    assert reward_type == RewardType.month_pass
    assert value == 270


def test_parse_hours_chinese_and_arabic():
    cases = [
        ("三小时卡", 3),
        ("「全区域通坐」三个小时", 3),
        ("3小时体验卡", 3),
        ("自习室 3 小时", 3),
        ("3h体验", 3),
        ("两小时", 2),
        ("二小时", 2),
        ("四小时", 4),
        ("十二小时", 12),
        ("「可分次·十次通用库」50小时", 50),
        ("知行岛24小时自习室三小时卡", 3),
        ("知行岛24小时畅学卡", 24),
    ]
    for title, expected_hours in cases:
        assert parse_hours_from_name(title) == expected_hours, title
        reward_type, val = guess_reward_from_name(title)
        assert reward_type == RewardType.hours, title
        assert val == expected_hours, title


def test_guess_session_does_not_steal_50h():
    assert guess_reward_from_name("「可分次·十次通用库」50小时") == (RewardType.hours, 50)
    assert guess_reward_from_name("「全区域通用」十次卡") == (RewardType.session, 10)
    assert guess_reward_from_name("五次卡") == (RewardType.session, 5)


def test_guess_new_marketing_titles():
    cases = [
        ("开业特惠 | 专属月卡 | 位置不限", (RewardType.month_pass, 30)),
        ("新客2小时体验卡 | 灵活安排学习时间", (RewardType.hours, 2)),
        ("理工大店团购四小时", (RewardType.hours, 4)),
        ("90天备考冲刺卡 | 考研考公长期学习", (RewardType.quarter_pass, 90)),
        ("晚间学习月卡 | 上班族提升专享", (RewardType.night_monthly, 30)),
        ("晚间学习月卡 | 灵活安排", (RewardType.night_monthly, 30)),
        ("晚间月卡", (RewardType.night_monthly, 30)),
        ("晚间4小时体验卡", (RewardType.hours, 4)),
        ("10次学习卡 | 灵活安排学习计划", (RewardType.session, 10)),
        ("50小时学习卡 | 自由安排学习时间", (RewardType.hours, 50)),
        ("7天备考周卡 | 连续学习冲刺", (RewardType.week_pass, 7)),
        ("7天备考冲刺卡", (RewardType.week_pass, 7)),
        ("14天冲刺卡", (RewardType.week_pass, 14)),
        ("双周冲刺卡", (RewardType.week_pass, 14)),
        ("30天备考冲刺卡", (RewardType.month_pass, 30)),
        ("60天备考冲刺卡", (RewardType.month_pass, 60)),
        ("半年备考冲刺卡", (RewardType.month_pass, 180)),
        ("2天体验卡", (RewardType.day_pass, 2)),
        ("5天畅学卡", (RewardType.day_pass, 5)),
        ("「暑期」双月卡", (RewardType.month_pass, 60)),
        ("新客专享·30天学习月卡 | 长期备考推荐", (RewardType.month_pass, 30)),
        ("学习日卡 | 当天畅享学习空间", (RewardType.day_pass, 1)),
        ("单日卡 | 全区域通用", (RewardType.day_pass, 1)),
        ("24小时自习室 | 90天备考冲刺卡", (RewardType.quarter_pass, 90)),
        ("季卡（有效期180天）", (RewardType.quarter_pass, 90)),
        ("4小时体验卡（90天内有效）", (RewardType.hours, 4)),
    ]
    for title, expected in cases:
        assert guess_reward_from_name(title) == expected, title


def test_parse_days_ignores_validity_phrases():
    assert parse_pass_days_from_name("季卡（有效期180天）") is None
    assert parse_pass_days_from_name("4小时体验卡（90天内有效）") is None
    assert parse_pass_days_from_name("有效期180天·90天备考卡") == 90
    assert parse_pass_days_from_name("半年卡") == 180
    assert parse_pass_days_from_name("双周体验卡") == 14


if __name__ == "__main__":
    test_parse_nine_month_card()
    test_parse_bimonthly()
    test_parse_days()
    test_guess_nine_month_mapping()
    test_parse_hours_chinese_and_arabic()
    test_guess_session_does_not_steal_50h()
    test_guess_new_marketing_titles()
    test_parse_days_ignores_validity_phrases()
    print("ok")
