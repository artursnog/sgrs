from django.contrib import admin
from .models import EventoReserva, Reserva


class EventoReservaInline(admin.TabularInline):
    model = EventoReserva
    extra = 0
    can_delete = False
    fields = readonly_fields = ('momento', 'operacao', 'responsavel', 'detalhes')

    def has_view_permission(self, request, obj=None):
        return request.user.is_administrador

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(Reserva)
class ReservaAdmin(admin.ModelAdmin):
    """Histórico somente leitura; escrita ocorre no fluxo transacional do SGRS."""
    list_display = ('id', 'sala', 'usuario', 'data', 'horario_inicio', 'horario_fim', 'status')
    list_filter = ('status', 'data', 'sala__bloco')
    search_fields = ('sala__nome', 'usuario__nome', 'usuario__email')
    inlines = [EventoReservaInline]

    def has_view_permission(self, request, obj=None):
        return request.user.is_administrador

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
