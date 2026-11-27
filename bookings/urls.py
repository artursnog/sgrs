from django.urls import path
from . import views

app_name = 'bookings'
urlpatterns = [
    path('', views.booking_list, name='booking_list'),
    path('nova/', views.booking_create, name='booking_create'),
    path('solicitar/', views.booking_request, name='booking_request'),
    path('<int:pk>/aprovar/', views.booking_approve, name='booking_approve'),
    path('<int:pk>/recusar/', views.booking_reject, name='booking_reject'),
    path('<int:pk>/desistir/', views.booking_withdraw, name='booking_withdraw'),
    path('<int:pk>/', views.booking_detail, name='booking_detail'),
    path('<int:pk>/editar/', views.booking_update, name='booking_update'),
    path('<int:pk>/cancelar/', views.booking_cancel, name='booking_cancel'),
]
