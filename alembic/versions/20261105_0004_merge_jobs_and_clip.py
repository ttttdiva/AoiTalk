"""Merge the Agent Job platform and ClipIngest v5 migration heads.

The Agent Job platform branch (``20261105_0003_drop_agent_legacy``) and the
ClipIngest v5 foundation (``20261105_0001_clip_foundation``) were developed
independently from ``20261103_0002_agent_permissions``.  This revision is a
schema no-op that records their convergence so a fresh upgrade has one
canonical Alembic head.
"""

from __future__ import annotations


revision = "20261105_0004_merge_jobs_clip"
down_revision = ("20261105_0003_drop_agent_legacy", "20261105_0001_clip_foundation")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
