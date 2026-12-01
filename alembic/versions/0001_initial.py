"""Create the initial empty schema baseline."""

from collections.abc import Sequence

revision: str = "0001_initial"
down_revision: str | None = None
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    """Establish a migration head without creating business tables."""


def downgrade() -> None:
    """Remove the empty initial schema baseline."""
