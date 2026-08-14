# core/urls.py
from django.urls import path
from . import views

urlpatterns = [
    path('', views.home, name='home'),
    path('dashboard/', views.dashboard, name='dashboard'),
    path('login/', views.user_login, name='login'),
    path('signup/', views.user_signup, name='signup'),
    path('logout/', views.user_logout, name='logout'),
    path('update-profile/', views.update_profile, name='update_profile'),
    path('api/chat', views.ai_chat_endpoint, name='api_chat'),
    path('api/chats', views.get_recent_chats, name='api_recent_chats'),
    path('api/chats/<str:chat_id>', views.get_single_chat, name='api_single_chat'),
    path('logout/', views.user_logout, name='user_logout'),
]