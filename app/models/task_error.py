from sqlalchemy import Boolean, Enum, ForeignKey, LargeBinary, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.text_masking import mask_secrets_on_save
from app.domain.enums import ErrorCategory, TaskLogSource
from app.models.base import Base, BaseModelMixin, TimestampMixin


class TaskError(Base, BaseModelMixin, TimestampMixin):
    __tablename__ = "task_errors"

    task_id: Mapped[int] = mapped_column(
        ForeignKey("tasks.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    error_type: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        index=True,
    )

    message: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    stacktrace: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    error_category: Mapped[ErrorCategory | None] = mapped_column(
        Enum(ErrorCategory, name="error_category"),
        nullable=True,
    )

    is_retryable: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )

    source: Mapped[TaskLogSource | None] = mapped_column(
        Enum(TaskLogSource, name="task_error_source"),
        nullable=True,
    )

    code: Mapped[str | None] = mapped_column(
        String(80),
        nullable=True,
    )

    # 🔥 NOVO CAMPO (imagem do erro)
    error_screenshot: Mapped[bytes | None] = mapped_column(
        LargeBinary,
        nullable=True,
    )

    task = relationship("Task", back_populates="errors")

    @property
    def error_screenshot_base64(self) -> str | None:
        """Print do erro em base64 para os schemas (TaskErrorListItem/TaskErrorRead) lerem direto do modelo."""
        if not self.error_screenshot:
            return None
        import base64

        return base64.b64encode(self.error_screenshot).decode("ascii")
    

mask_secrets_on_save(TaskError, ("message", "stacktrace"))
