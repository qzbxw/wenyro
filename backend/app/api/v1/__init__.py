"""API v1 router: all routes live under /api/v1."""

from fastapi import APIRouter

from app.api.v1 import ai, auth, billing, chat, health, push, rooms, wishlist

api_router = APIRouter()
api_router.include_router(auth.router, tags=["auth"])
api_router.include_router(health.router, tags=["health"])
api_router.include_router(push.router, tags=["push"])
api_router.include_router(rooms.router, tags=["rooms"])
api_router.include_router(wishlist.router, tags=["wishlist"])
api_router.include_router(chat.router, tags=["chat"])
api_router.include_router(ai.router, tags=["ai"])
api_router.include_router(billing.router, tags=["billing"])
