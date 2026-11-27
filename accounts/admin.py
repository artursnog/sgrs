from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .forms import UsuarioCreateForm, UsuarioUpdateForm
from .models import Usuario


@admin.register(Usuario)
class UsuarioAdmin(UserAdmin):
    add_form = UsuarioCreateForm
    form = UsuarioUpdateForm
    model = Usuario
    list_display = ["nome", "email", "tipo_perfil", "esta_ativo"]
    list_filter = ["tipo_perfil", "esta_ativo"]
    search_fields = ["nome", "email"]
    ordering = ["nome"]
    fieldsets = (
        (None, {"fields": ("nome", "email", "tipo_perfil", "esta_ativo")}),
        ("Alterar senha", {"fields": ("password1", "password2")}),
    )
    add_fieldsets = ((None, {"fields": ("nome", "email", "tipo_perfil", "esta_ativo", "password1", "password2")}),)
    filter_horizontal = ()

    def has_module_permission(self, request):
        return request.user.is_administrador

    def has_view_permission(self, request, obj=None):
        return request.user.is_administrador

    def has_add_permission(self, request):
        return request.user.is_administrador

    def has_change_permission(self, request, obj=None):
        return request.user.is_administrador

    def has_delete_permission(self, request, obj=None):
        return False
