"""How dates, times and numbers are written on every screen (ADR-095): 2026-12-28, 2026-12-28 21:05, 1,234."""
DATE_FORMAT = SHORT_DATE_FORMAT = 'Y-m-d'
DATETIME_FORMAT = SHORT_DATETIME_FORMAT = 'Y-m-d H:i'
TIME_FORMAT = 'H:i'
YEAR_MONTH_FORMAT = 'Y-m'
MONTH_DAY_FORMAT = 'm-d'
FIRST_DAY_OF_WEEK = 0  # Sunday
DATE_INPUT_FORMATS = ['%Y-%m-%d', '%Y%m%d']
TIME_INPUT_FORMATS = ['%H:%M', '%H:%M:%S']
DATETIME_INPUT_FORMATS = ['%Y-%m-%d %H:%M', '%Y-%m-%dT%H:%M', '%Y-%m-%d %H:%M:%S']
DECIMAL_SEPARATOR = '.'
THOUSAND_SEPARATOR = ','
NUMBER_GROUPING = 3
