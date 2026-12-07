"""スケジュールの入口のcron式（design.md §4.2）。

5項目（分・時・日・月・曜日）の標準の形だけを読む：`*`、数、範囲（`1-5`）、間隔（`*/15`・`1-30/5`）、並び（`1,15`）。
月と曜日は英語の3文字の名前（`JAN`・`MON`）も受け、曜日の7は日曜日にする。日と曜日の両方を指定したら、どちらかに合う日に
動く（cronと同じ）。時刻は基盤のタイムゾーンで解釈する。夏時間で存在しない時刻は飛ばし、2回ある時刻は1回目だけにする。
"""

import calendar
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.utils.translation import gettext as _

MONTH_NAMES = {name.upper(): i for i, name in enumerate(calendar.month_abbr) if name}
DAY_NAMES = {"SUN": 0, "MON": 1, "TUE": 2, "WED": 3, "THU": 4, "FRI": 5, "SAT": 6}
# 次の時刻を探す日数の上限（2月29日だけ等も見つかるよう、閏年を含む8年）
SEARCH_DAYS = 366 * 8
MAX_LENGTH = 100


class CronError(ValueError):
    pass


@dataclass(frozen=True)
class _Field:
    label: str
    low: int
    high: int
    names: dict[str, int] | None = None


FIELDS = (
    _Field("分", 0, 59),
    _Field("時", 0, 23),
    _Field("日", 1, 31),
    _Field("月", 1, 12, MONTH_NAMES),
    _Field("曜日", 0, 7, DAY_NAMES),
)


def _number(text: str, field: _Field) -> int:
    if field.names and text.upper() in field.names:
        return field.names[text.upper()]
    if not text.isdigit():
        raise CronError(_("%(field)sの値「%(value)s」を読めません") % {"field": field.label, "value": text})
    value = int(text)
    if not field.low <= value <= field.high:
        raise CronError(
            _("%(field)sは%(low)s〜%(high)sで指定してください")
            % {"field": field.label, "low": field.low, "high": field.high}
        )
    return value


def _parse_field(text: str, field: _Field) -> tuple[frozenset[int], bool]:
    """（値の集合、`*` か）"""
    values: set[int] = set()
    for part in text.split(","):
        if not part:
            raise CronError(_("%(field)sの指定が空です") % {"field": field.label})
        body, _sep, step_text = part.partition("/")
        step = 1
        if _sep:
            if not step_text.isdigit() or int(step_text) < 1:
                raise CronError(
                    _("%(field)sの間隔「%(value)s」を読めません") % {"field": field.label, "value": step_text}
                )
            step = int(step_text)
        if body == "*":
            low, high = field.low, field.high
        elif "-" in body:
            first, last = body.split("-", 1)
            low, high = _number(first, field), _number(last, field)
            if low > high:
                raise CronError(_("%(field)sの範囲「%(value)s」が逆です") % {"field": field.label, "value": body})
        else:
            low = _number(body, field)
            high = field.high if _sep else low
        values.update(range(low, high + 1, step))
    return frozenset(values), text == "*"


@dataclass(frozen=True)
class CronSpec:
    expression: str
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]  # 0が日曜日
    any_day: bool
    any_weekday: bool

    def _day_matches(self, day: date) -> bool:
        if day.month not in self.months:
            return False
        in_days = day.day in self.days
        in_weekdays = (day.isoweekday() % 7) in self.weekdays
        if self.any_day and self.any_weekday:
            return True
        if self.any_day:
            return in_weekdays
        if self.any_weekday:
            return in_days
        return in_days or in_weekdays  # 両方を指定したら、どちらかに合う日（cronと同じ）

    def next_after(self, moment: datetime, tz: ZoneInfo | None = None) -> datetime | None:
        """`moment` より後で、最初に合う時刻（tz付き）。見つからなければ None"""
        tz = tz or default_timezone()
        local = moment.astimezone(tz)
        start = local.replace(second=0, microsecond=0) + timedelta(minutes=1)
        times = sorted(time(h, m) for h in self.hours for m in self.minutes)
        day = start.date()
        for _offset in range(SEARCH_DAYS):
            if self._day_matches(day):
                for at in times:
                    if day == start.date() and at < start.time():
                        continue
                    candidate = datetime.combine(day, at, tzinfo=tz)
                    # 夏時間で存在しない時刻（UTCへ変えて戻すと時刻がずれる）は飛ばす
                    if candidate.astimezone(ZoneInfo("UTC")).astimezone(tz).replace(tzinfo=None) != candidate.replace(
                        tzinfo=None
                    ):
                        continue
                    if candidate > moment:
                        return candidate
            day += timedelta(days=1)
        return None

    def upcoming(self, moment: datetime, count: int, tz: ZoneInfo | None = None) -> list[datetime]:
        result: list[datetime] = []
        current: datetime | None = moment
        while len(result) < count and current is not None:
            current = self.next_after(current, tz)
            if current is not None:
                result.append(current)
        return result


def default_timezone() -> ZoneInfo:
    return ZoneInfo(settings.TIME_ZONE)


def parse(expression: str) -> CronSpec:
    """cron式を読む。読めない・実行される日がない式は CronError（利用者に見せる文）"""
    text = " ".join(expression.split())
    if not text:
        raise CronError(_("cron式を入力してください"))
    if len(text) > MAX_LENGTH:
        raise CronError(_("cron式が長すぎます"))
    parts = text.split(" ")
    if len(parts) != len(FIELDS):
        raise CronError(_("cron式は5項目（分・時・日・月・曜日）を空白で区切って書いてください"))
    parsed = [_parse_field(part, field) for part, field in zip(parts, FIELDS, strict=True)]
    weekdays = frozenset(v % 7 for v in parsed[4][0])
    spec = CronSpec(
        expression=text,
        minutes=parsed[0][0],
        hours=parsed[1][0],
        days=parsed[2][0],
        months=parsed[3][0],
        weekdays=weekdays,
        any_day=parsed[2][1],
        any_weekday=parsed[4][1],
    )
    if not _has_day(spec):
        raise CronError(_("この指定では実行される日がありません"))
    return spec


def _has_day(spec: CronSpec) -> bool:
    """1年のどこかに合う日があるか（2月30日だけ等を断る。2月29日は閏年にある）"""
    if not spec.any_weekday:
        return True  # 曜日の指定があれば、どの月にもその曜日がある
    return any(day <= calendar.monthrange(2028, month)[1] for month in spec.months for day in spec.days)
