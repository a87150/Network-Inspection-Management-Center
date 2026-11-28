"""把 tzdata 的 TZif 文件转成 MariaDB 时区表的 SQL（生成 tmp/tz_full.sql）。

Linux 上用官方工具即可：

    mariadb-tzinfo-to-sql /usr/share/zoneinfo | mysql -u root mysql

Windows 版 MariaDB 自带的 mariadb-tzinfo-to-sql / mysql_tzinfo_to_sql 打不开任何
时区文件（对每个文件都报 not regular file，单文件模式和短路径也一样），所以按
RFC 8536 自己解 tzdata 包里的 TZif：

    python deploy/tzinfo_to_sql.py
    mysql -u root -p mysql < tmp/tz_full.sql

导入后**必须重启数据库服务**——MariaDB 把时区数据缓存在进程内存里，改表后
FLUSH TABLES 清不掉，只有重启才会重新加载。

两个踩过的坑写在这里，免得下次重新发现：
  * TZif header 是 4 magic + 1 version + 15 reserved + 6 个 4 字节计数 = 44 字节，
    计数在 20..44，不是 5..29。
  * time_zone 表是每个时区一行 (Time_zone_id, Use_leap_seconds)。只插一行会让
    MariaDB 报 Can't find description of time zone '<id>'，CONVERT_TZ 全线返回 NULL。
  * tzdata 是 slim 格式，未来夏令时规则在 TZif footer 的 POSIX TZ 字符串里，
    MariaDB 不解析。所以用 zoneinfo 把 2007 年之后的变化补成真实转换点。
"""
import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'tmp' / 'tz_full.sql'


def parse_tzif(raw):
    if raw[:4] != b'TZif':
        raise ValueError('not a TZif file')
    version = raw[4:5]
    # header 是 4 magic + 1 version + 15 reserved + 6 个 4 字节计数 = 44 字节，
    # 计数在 20..44。按 5..29 读会把 reserved 当成计数（第一版就是这么错的）。
    counts = struct.unpack('>6I', raw[20:44])
    pos = 44
    if version == b'\x00':
        wid = 4
        fmt = 'i'
    else:
        isutcnt, isstdcnt, leapcnt, timecnt, typecnt, charcnt = counts
        pos += timecnt * 4 + timecnt + typecnt * 6 + charcnt + leapcnt * 8 + isstdcnt + isutcnt
        counts = struct.unpack('>6I', raw[pos + 20:pos + 44])
        pos += 44
        wid = 8
        fmt = 'q'
    isutcnt, isstdcnt, leapcnt, timecnt, typecnt, charcnt = counts

    transitions = list(struct.unpack('>%d%s' % (timecnt, fmt), raw[pos:pos + timecnt * wid]))
    pos += timecnt * wid
    indices = list(raw[pos:pos + timecnt])
    pos += timecnt
    types = []
    for _ in range(typecnt):
        utoff, isdst, abbrind = struct.unpack('>iBB', raw[pos:pos + 6])
        types.append((utoff, isdst, abbrind))
        pos += 6
    names = raw[pos:pos + charcnt]
    return transitions, indices, types, names


def abbreviation(blob, index):
    end = blob.find(b'\x00', index)
    return blob[index:end if end >= 0 else len(blob)].decode('ascii', 'replace').replace("'", "")


def quote(value):
    return "'" + str(value).replace("'", "''") + "'"


def future_transitions(zone_name, after):
    """tzdata 是 slim 格式：TZif 只存历史转换点，未来的夏令时规则放在 footer 的
    POSIX TZ 字符串里，MariaDB 不解析它。超出最后一个转换点的时间会一直用最后一个
    类型，于是有夏令时的时区在「现在」会差一小时（纽约 2026-01 被算成 EDT）。
    这里用 zoneinfo 逐 6 小时采样，把差额补成真实的转换点。
    """
    from datetime import datetime, timedelta, timezone as dt_timezone
    from zoneinfo import ZoneInfo

    zone = ZoneInfo(zone_name)
    step = timedelta(hours=6)
    end = datetime(2045, 1, 1, tzinfo=dt_timezone.utc)
    moment = datetime.fromtimestamp(max(after, 0), dt_timezone.utc)
    if moment < datetime(2007, 1, 1, tzinfo=dt_timezone.utc):
        moment = datetime(2007, 1, 1, tzinfo=dt_timezone.utc)
    previous = moment.astimezone(zone).utcoffset()
    found = []
    while moment < end:
        moment += step
        current = moment.astimezone(zone).utcoffset()
        if current == previous:
            continue
        low, high = moment - step, moment
        while high - low > timedelta(seconds=1):
            middle = low + (high - low) / 2
            if middle.astimezone(zone).utcoffset() == previous:
                low = middle
            else:
                high = middle
        found.append((int(high.timestamp()), int(current.total_seconds())))
        previous = current
    return found


def main():
    import tzdata

    base = Path(tzdata.__file__).parent / 'zoneinfo'
    lines = [
        'DELETE FROM time_zone_transition;',
        'DELETE FROM time_zone_transition_type;',
        'DELETE FROM time_zone_name;',
        'DELETE FROM time_zone;',
        'SET @tzid := 0;',
    ]
    zones = 0
    for path in sorted(base.rglob('*')):
        if not path.is_file() or path.name == '__init__.py':
            continue
        name = path.relative_to(base).as_posix()
        try:
            transitions, indices, types, names = parse_tzif(path.read_bytes())
        except Exception as error:
            print('skip', name, error)
            continue
        zones += 1
        lines.append('SET @tzid := @tzid + 1;')
        # time_zone 是每个时区一行（Time_zone_id, Use_leap_seconds）。只插一行
        # 'N' 会让 MariaDB 报 Can't find description of time zone '<id>'。
        lines.append("INSERT INTO time_zone (Time_zone_id, Use_leap_seconds) "
                     "VALUES (@tzid, 'N');")
        lines.append('INSERT INTO time_zone_name (Name, Time_zone_id) VALUES (%s, @tzid);'
                     % quote(name))
        if transitions and name.count('/') >= 0:
            by_offset = {}
            for index, (utoff, _isdst, _abbrind) in enumerate(types):
                by_offset.setdefault(utoff, index)
            for when, offset in future_transitions(name, transitions[-1]):
                if offset not in by_offset:
                    by_offset[offset] = len(types)
                    types.append((offset, 0, 0))
                transitions.append(when)
                indices.append(by_offset[offset])
        values = ['(@tzid, %d, %d, %d, %s)' % (i, utoff, isdst, quote(abbreviation(names, abbrind)))
                  for i, (utoff, isdst, abbrind) in enumerate(types)]
        if values:
            lines.append('INSERT INTO time_zone_transition_type '
                         '(Time_zone_id, Transition_type_id, `Offset`, Is_DST, Abbreviation) VALUES '
                         + ', '.join(values) + ';')
        if transitions:
            rows = ['(@tzid, %d, %d)' % (when, indices[i]) for i, when in enumerate(transitions)]
            lines.append('INSERT INTO time_zone_transition '
                         '(Time_zone_id, Transition_time, Transition_type_id) VALUES '
                         + ', '.join(rows) + ';')
    OUT.write_text('\n'.join(lines) + '\n', encoding='ascii')
    print('zones=%d sqlBytes=%d lines=%d' % (zones, OUT.stat().st_size, len(lines)))


if __name__ == '__main__':
    main()
