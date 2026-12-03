"""Central registration point for version 1 API routes."""

from fastapi import APIRouter

from app.api.v1.activity_logs import router as activity_logs_router
from app.api.v1.auth import router as auth_router
from app.api.v1.comments import router as comments_router
from app.api.v1.health import router as health_router
from app.api.v1.members import router as members_router
from app.api.v1.project_members import router as project_members_router
from app.api.v1.projects import router as projects_router
from app.api.v1.realtime import router as realtime_router
from app.api.v1.tasks import router as tasks_router
from app.api.v1.users import router as users_router
from app.api.v1.workspaces import router as workspaces_router

api_router = APIRouter()
api_router.include_router(health_router, tags=["health"])
api_router.include_router(auth_router, tags=["authentication"])
api_router.include_router(users_router, tags=["users"])
api_router.include_router(workspaces_router, tags=["workspaces"])
api_router.include_router(activity_logs_router, tags=["activity logs"])
api_router.include_router(members_router, tags=["workspace members"])
api_router.include_router(projects_router, tags=["projects"])
api_router.include_router(project_members_router, tags=["project members"])
api_router.include_router(tasks_router, tags=["tasks"])
api_router.include_router(comments_router, tags=["comments"])
api_router.include_router(realtime_router)
