"""Load a minimal notification after checking current assignment and visibility."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.orm import Session

from app.repositories.project import ProjectRepository
from app.repositories.task import TaskRepository
from app.repositories.user import UserRepository
from app.repositories.workspace_member import WorkspaceMemberRepository


@dataclass(frozen=True)
class AssignmentEmail:
    recipient: str
    task_title: str
    project_name: str


class AssignmentNotificationService:
    def __init__(self, session: Session) -> None:
        self.session = session

    def load(self, task_id: UUID, recipient_id: UUID) -> AssignmentEmail | None:
        with self.session.begin():
            task = TaskRepository(self.session).get_by_id(task_id)
            if task is None or task.assigned_to != recipient_id:
                return None
            user = UserRepository(self.session).get_by_id(recipient_id)
            if user is None or not user.is_active:
                return None
            membership = WorkspaceMemberRepository(self.session).get(
                task.workspace_id, recipient_id
            )
            if membership is None:
                return None
            project = ProjectRepository(self.session).get_accessible(
                task.workspace_id, task.project_id, recipient_id
            )
            if project is None:
                return None
            return AssignmentEmail(user.email, task.title, project.name)
