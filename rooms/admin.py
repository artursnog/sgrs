from django.contrib import admin

from .models import Equipamento, Sala


class AdministratorPermissions:
    def has_module_permission(self, request):
        return request.user.is_administrador

    def has_view_permission(self, request, obj=None):
        return request.user.is_administrador

    def has_add_permission(self, request):
        return request.user.is_administrador

    def has_change_permission(self, request, obj=None):
        return request.user.is_administrador

    def has_delete_permission(self, request, obj=None):
        return request.user.is_administrador


@admin.register(Sala)
class SalaAdmin(AdministratorPermissions, admin.ModelAdmin):
    list_display = ["nome", "bloco", "capacidade", "situacao"]
    list_filter = ["situacao", "bloco"]
    search_fields = ["nome", "bloco"]


@admin.register(Equipamento)
class EquipamentoAdmin(AdministratorPermissions, admin.ModelAdmin):
    list_display = ["nome", "sala", "quantidade", "estado_conservacao", "atualizado_em"]
    list_filter = ["estado_conservacao", "sala__bloco"]
    search_fields = ["nome", "sala__nome"]
