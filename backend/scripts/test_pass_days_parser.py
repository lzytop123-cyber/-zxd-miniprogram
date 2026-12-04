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


if __name__ == "__main__":
    test_parse_nine_month_card()
    test_parse_bimonthly()
    test_parse_days()
    test_guess_nine_month_mapping()
    test_parse_hours_chinese_and_arabic()
    test_guess_session_does_not_steal_50h()
    print("ok")
