from .models import Notificacao


def notificacoes(request):
    """Avisos não vistos do usuário logado, para o contador do menu e o painel da tela inicial."""
    if not getattr(request, 'user', None) or not request.user.is_authenticated:
        return {}
    nao_vistas = Notificacao.objects.filter(destinatario=request.user, lida_em__isnull=True)
    return {
        'notificacoes_total': nao_vistas.count(),
        'notificacoes_recentes': list(nao_vistas.select_related('reserva')[:5]),
    }
