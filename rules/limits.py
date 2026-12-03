"""Data fault limits. Starting values: change them here and nowhere else."""

from datetime import timedelta

SPLIT_P_VALUE = 0.0005  # uneven split below this (Microsoft's threshold)
BOTH_GROUPS_SHARE = 0.005  # more than this share of users in both groups ...
BOTH_GROUPS_USERS = 1  # ... and more than this many users
STALE_AFTER = timedelta(hours=48)  # while running
LATE_DATA_ALLOWANCE = timedelta(hours=48)  # after the planned end
