from django.urls import path

from . import views

app_name = "rooms"
urlpatterns = [
    path("", views.availability, name="availability"),
    path("gerenciar/", views.room_list, name="room_list"),
    path("nova/", views.room_create, name="room_create"),
    path("<int:pk>/", views.room_detail, name="room_detail"),
    path("<int:pk>/editar/", views.room_update, name="room_update"),
    path("<int:pk>/interditar/", views.room_block, name="room_block"),
    path("interdicoes/<int:pk>/remover/", views.room_unblock, name="room_unblock"),
    path("<int:pk>/excluir/", views.room_delete, name="room_delete"),
    path("<int:sala_pk>/equipamentos/novo/", views.equipment_create, name="equipment_create"),
    path("equipamentos/<int:pk>/editar/", views.equipment_update, name="equipment_update"),
    path("equipamentos/<int:pk>/excluir/", views.equipment_delete, name="equipment_delete"),
]
