from datetime import time

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import DatabaseError
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods

from core.forms import DataField
from core.permissions import administrador_required
from rooms.models import Interdicao, Sala

from . import horarios
from .forms import ReservaForm, SolicitacaoForm
from .models import Notificacao, Reserva
from .services import approve_request, cancel_booking, reject_request, request_booking, save_booking, withdraw_request


TEMPORARY_ERROR = 'Falha temporária ao salvar a reserva. Nenhuma operação foi confirmada; tente novamente.'


def visible_bookings(user):
    queryset = Reserva.objects.select_related('sala', 'usuario', 'criada_por')
    return queryset if user.is_administrador else queryset.filter(usuario=user)


# Erros do modelo sobre início/término aparecem nos blocos, que é o que a pessoa escolheu.
CAMPO_NA_TELA = {'horario_inicio': 'blocos', 'horario_fim': 'blocos'}


def add_validation_errors(form, error):
    if hasattr(error, 'message_dict'):
        for field, errors in error.message_dict.items():
            field = CAMPO_NA_TELA.get(field, field)
            form.add_error(field if field in form.fields else None, errors)
    else:
        form.add_error(None, error)


@login_required
@require_http_methods(['GET'])
def booking_list(request):
    queryset = visible_bookings(request.user).order_by('-data', '-horario_inicio', '-pk')
    
    # Captura dos filtros da URL
    selected_status = request.GET.get('status', '')
    selected_data = request.GET.get('data', '')
    selected_sala = request.GET.get('sala', '')
    selected_responsavel = request.GET.get('responsavel', '').strip()

    if selected_status in Reserva.Status.values:
        queryset = queryset.filter(status=selected_status)
    
    data_invalida = False
    if selected_data:
        try:
            queryset = queryset.filter(data=DataField().clean(selected_data))
        except ValidationError:
            data_invalida = True  # avisa na tela em vez de ignorar em silêncio

    if selected_sala.isdigit():
        queryset = queryset.filter(sala_id=int(selected_sala))

    if selected_responsavel and request.user.is_administrador:
        queryset = queryset.filter(usuario__nome__icontains=selected_responsavel)

    page = Paginator(queryset, 20).get_page(request.GET.get('page'))
    
    # Monta a querystring sem o parâmetro 'page' para manter os filtros na paginação
    query_params = request.GET.copy()
    query_params.pop('page', None)

    return render(request, 'bookings/booking_list.html', {
        'bookings': page,
        'page_obj': page,
        'selected_status': selected_status,
        'selected_data': selected_data,
        'selected_sala': selected_sala,
        'selected_responsavel': selected_responsavel,
        'data_invalida': data_invalida,
        'salas': Sala.objects.order_by('bloco', 'nome'),
        'status_choices': Reserva.Status.choices,
        'filter_querystring': query_params.urlencode(),
        'pending_count': Reserva.objects.filter(status='PENDENTE').count() if request.user.is_administrador else 0,
    })


@login_required
@require_http_methods(['GET'])
def booking_detail(request, pk):
    booking = get_object_or_404(visible_bookings(request.user), pk=pk)
    # Abrir a reserva conta como ter visto os avisos sobre ela.
    booking.notificacoes.filter(destinatario=request.user, lida_em__isnull=True).update(lida_em=timezone.now())
    # A trilha identifica administradores; só eles a consultam (RNF-11).
    eventos = booking.eventos.select_related('responsavel') if request.user.is_administrador else []
    return render(request, 'bookings/booking_detail.html', {'booking': booking, 'eventos': eventos})


def initial_from(request, booking=None):
    """Valores iniciais: os da reserva em edição, ou os que vieram no link (?sala=&data=&horario_inicio=)."""
    if booking is not None:
        initial = {field: getattr(booking, field) for field in ('sala', 'usuario', 'data')}
        return {**initial, **ReservaForm.initial_do_intervalo(booking.horario_inicio, booking.horario_fim)}
    initial = {field: request.GET[field] for field in ('sala', 'data', 'turno') if field in request.GET}
    if request.GET.getlist('blocos'):
        initial['blocos'] = request.GET.getlist('blocos')
    elif 'horario_inicio' in request.GET and 'horario_fim' in request.GET:
        try:
            inicio, fim = (time.fromisoformat(request.GET[key]) for key in ('horario_inicio', 'horario_fim'))
        except ValueError:
            pass
        else:
            initial.update(ReservaForm.initial_do_intervalo(inicio, fim))
    return initial


def edit_booking(request, booking=None):
    if booking is not None and booking.status == 'CANCELADA':
        messages.warning(request, 'Reservas canceladas são mantidas no histórico. Crie uma nova reserva para agendar outro período.')
        return redirect('bookings:booking_detail', pk=booking.pk)
    if booking is not None and booking.status != 'ATIVA':
        messages.warning(request, 'Somente reservas ativas podem ser editadas. Aprove ou recuse a solicitação.')
        return redirect('bookings:booking_detail', pk=booking.pk)
    form = ReservaForm(request.POST if request.method == 'POST' else None, initial=initial_from(request, booking))
    if booking is not None:
        form.fields.pop('repetir_semanalmente', None)
        form.fields.pop('data_fim_repeticao', None)
    if request.method == 'POST' and form.is_valid():
        try:
            saved = save_booking(actor=request.user, booking=booking, **form.dados_reserva())
        except ValidationError as error:
            add_validation_errors(form, error)
        except DatabaseError:
            form.add_error(None, TEMPORARY_ERROR)
        else:
            total = getattr(saved, 'total_da_serie', 1)
            if total > 1:
                messages.success(request, f'{total} reservas semanais registradas com sucesso. Esta é a primeira (#{saved.pk}).')
            else:
                messages.success(request, f'Reserva #{saved.pk} {"atualizada" if booking else "registrada"} com sucesso.')
            return redirect('bookings:booking_detail', pk=saved.pk)
    return render(request, 'bookings/booking_form.html', {'form': form, 'booking': booking})


@login_required
@require_http_methods(['GET'])
def block_occupancy(request):
    """Blocos já ocupados de uma sala num dia, para o formulário marcar na tabela.

    Mesma projeção pública da tela de disponibilidade: só horários, sem o responsável.
    """
    try:
        sala = Sala.objects.get(pk=int(request.GET.get('sala', '')))
        data = DataField().clean(request.GET.get('data', ''))  # aceita dd/mm/aaaa, como o campo da tela
    except (ValueError, ValidationError, Sala.DoesNotExist):
        return JsonResponse({'ocupados': []})
    reservas = Reserva.objects.filter(sala=sala, data=data, status=Reserva.Status.ATIVA)
    exceto = request.GET.get('exceto', '')
    if exceto.isdigit() and request.user.is_administrador:
        reservas = reservas.exclude(pk=int(exceto))  # a própria reserva em edição não bloqueia
    interdicao = Interdicao.vigente(sala.pk, data)
    if sala.situacao == Sala.Situacao.INDISPONIVEL or interdicao:
        # Sala fechada nesse dia: todos os blocos indisponíveis, com o motivo da interdição.
        aviso = f'Sala interditada {interdicao.periodo}: {interdicao.motivo}' if interdicao else 'Sala indisponível.'
        return JsonResponse({'ocupados': [b.codigo for b in horarios.BLOCOS], 'sala_indisponivel': True, 'aviso': aviso})
    return JsonResponse({
        'ocupados': horarios.ocupados(reservas.values_list('horario_inicio', 'horario_fim')),
        'sala_indisponivel': False,
    })


@administrador_required
@require_http_methods(['GET', 'POST'])
def booking_create(request):
    return edit_booking(request)


@administrador_required
@require_http_methods(['GET', 'POST'])
def booking_update(request, pk):
    return edit_booking(request, get_object_or_404(Reserva, pk=pk))


@administrador_required
@require_http_methods(['GET', 'POST'])
def booking_cancel(request, pk):
    booking = get_object_or_404(Reserva.objects.select_related('sala', 'usuario'), pk=pk)
    if request.method == 'POST':
        try:
            cancel_booking(actor=request.user, booking=booking, motivo=request.POST.get('motivo', ''))
        except ValidationError as error:
            messages.error(request, ' '.join(error.messages))
        except DatabaseError:
            messages.error(request, TEMPORARY_ERROR)
        else:
            messages.success(request, f'Reserva #{booking.pk} cancelada. O período está liberado na agenda.')
            return redirect('bookings:booking_detail', pk=booking.pk)
    return render(request, 'bookings/booking_cancel.html', {'booking': booking})


@login_required
@require_http_methods(['GET', 'POST'])
def booking_request(request):
    """Autosserviço: o usuário comum pede uma reserva para si; a administração decide."""
    if request.user.is_administrador:
        query = request.GET.urlencode()
        return redirect(reverse('bookings:booking_create') + (f'?{query}' if query else ''))
    form = SolicitacaoForm(request.POST if request.method == 'POST' else None, initial=initial_from(request))
    if request.method == 'POST' and form.is_valid():
        try:
            saved = request_booking(actor=request.user, **form.dados_reserva())
        except ValidationError as error:
            add_validation_errors(form, error)
        except DatabaseError:
            form.add_error(None, TEMPORARY_ERROR)
        else:
            messages.success(request, f'Solicitação #{saved.pk} enviada. O horário só fica reservado depois da aprovação da administração.')
            return redirect('bookings:booking_detail', pk=saved.pk)
    return render(request, 'bookings/booking_request.html', {'form': form})


def _apply_decision(request, booking, action, success, **extra):
    try:
        action(actor=request.user, booking=booking, **extra)
    except ValidationError as error:
        messages.error(request, ' '.join(error.messages))
    except DatabaseError:
        messages.error(request, TEMPORARY_ERROR)
    else:
        messages.success(request, success)
    return redirect('bookings:booking_detail', pk=booking.pk)


@administrador_required
@require_http_methods(['POST'])
def booking_approve(request, pk):
    booking = get_object_or_404(Reserva, pk=pk)
    return _apply_decision(request, booking, approve_request, f'Solicitação #{booking.pk} aprovada. A reserva está ativa e ocupa a agenda.')


@administrador_required
@require_http_methods(['POST'])
def booking_reject(request, pk):
    booking = get_object_or_404(Reserva, pk=pk)
    return _apply_decision(request, booking, reject_request, f'Solicitação #{booking.pk} recusada.', motivo=request.POST.get('motivo', ''))


@login_required
@require_http_methods(['POST'])
def booking_withdraw(request, pk):
    # visible_bookings: pedido de terceiro responde 404, sem revelar que existe.
    booking = get_object_or_404(visible_bookings(request.user), pk=pk)
    return _apply_decision(request, booking, withdraw_request, f'Solicitação #{booking.pk} retirada.')



@login_required
@require_http_methods(['GET'])
def notification_list(request):
    page = Paginator(request.user.notificacoes.select_related('reserva__sala'), 20).get_page(request.GET.get('page'))
    return render(request, 'bookings/notification_list.html', {'page_obj': page})


def _voltar(request):
    destino = request.POST.get('next', '')
    if url_has_allowed_host_and_scheme(destino, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return redirect(destino)
    return redirect('bookings:notification_list')


@login_required
@require_http_methods(['POST'])
def notification_dismiss(request, pk):
    # Filtra pelo destinatário: o aviso de outra pessoa responde 404.
    notificacao = get_object_or_404(Notificacao, pk=pk, destinatario=request.user)
    if notificacao.lida_em is None:
        notificacao.lida_em = timezone.now()
        notificacao.save(update_fields=['lida_em'])
    return _voltar(request)


@login_required
@require_http_methods(['POST'])
def notification_dismiss_all(request):
    request.user.notificacoes.filter(lida_em__isnull=True).update(lida_em=timezone.now())
    return _voltar(request)
