from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import DatabaseError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from core.permissions import administrador_required
from .forms import ReservaForm, SolicitacaoForm
from .models import Reserva
from .services import approve_request, cancel_booking, reject_request, request_booking, save_booking, withdraw_request


TEMPORARY_ERROR = 'Falha temporária ao salvar a reserva. Nenhuma operação foi confirmada; tente novamente.'


def visible_bookings(user):
    queryset = Reserva.objects.select_related('sala', 'usuario', 'criada_por')
    return queryset if user.is_administrador else queryset.filter(usuario=user)


def add_validation_errors(form, error):
    if hasattr(error, 'message_dict'):
        for field, errors in error.message_dict.items():
            form.add_error(field if field in form.fields else None, errors)
    else:
        form.add_error(None, error)


@login_required
@require_http_methods(['GET'])
def booking_list(request):
    queryset = visible_bookings(request.user).order_by('-data', '-horario_inicio', '-pk')
    selected_status = request.GET.get('status', '')
    if selected_status in Reserva.Status.values:
        queryset = queryset.filter(status=selected_status)
    page = Paginator(queryset, 20).get_page(request.GET.get('page'))
    return render(request, 'bookings/booking_list.html', {
        'bookings': page, 'page_obj': page, 'selected_status': selected_status, 'status_choices': Reserva.Status.choices,
        'pending_count': Reserva.objects.filter(status='PENDENTE').count() if request.user.is_administrador else 0,
    })


@login_required
@require_http_methods(['GET'])
def booking_detail(request, pk):
    booking = get_object_or_404(visible_bookings(request.user), pk=pk)
    # A trilha identifica administradores; só eles a consultam (RNF-11).
    eventos = booking.eventos.select_related('responsavel') if request.user.is_administrador else []
    return render(request, 'bookings/booking_detail.html', {'booking': booking, 'eventos': eventos})


def edit_booking(request, booking=None):
    if booking is not None and booking.status == 'CANCELADA':
        messages.warning(request, 'Reservas canceladas são mantidas no histórico. Crie uma nova reserva para agendar outro período.')
        return redirect('bookings:booking_detail', pk=booking.pk)
    if booking is not None and booking.status != 'ATIVA':
        messages.warning(request, 'Somente reservas ativas podem ser editadas. Aprove ou recuse a solicitação.')
        return redirect('bookings:booking_detail', pk=booking.pk)
    if booking is None:
        initial = {field: request.GET[field] for field in ('sala', 'data', 'horario_inicio', 'horario_fim') if field in request.GET}
    else:
        initial = {field: getattr(booking, field) for field in ('sala', 'usuario', 'data', 'horario_inicio', 'horario_fim')}
    form = ReservaForm(request.POST if request.method == 'POST' else None, initial=initial)
    if request.method == 'POST' and form.is_valid():
        try:
            saved = save_booking(actor=request.user, booking=booking, **form.cleaned_data)
        except ValidationError as error:
            add_validation_errors(form, error)
        except DatabaseError:
            form.add_error(None, TEMPORARY_ERROR)
        else:
            messages.success(request, f'Reserva #{saved.pk} {"atualizada" if booking else "registrada"} com sucesso.')
            return redirect('bookings:booking_detail', pk=saved.pk)
    return render(request, 'bookings/booking_form.html', {'form': form, 'booking': booking})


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
            cancel_booking(actor=request.user, booking=booking)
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
    initial = {field: request.GET[field] for field in ('sala', 'data', 'horario_inicio', 'horario_fim') if field in request.GET}
    form = SolicitacaoForm(request.POST if request.method == 'POST' else None, initial=initial)
    if request.method == 'POST' and form.is_valid():
        try:
            saved = request_booking(actor=request.user, **form.cleaned_data)
        except ValidationError as error:
            add_validation_errors(form, error)
        except DatabaseError:
            form.add_error(None, TEMPORARY_ERROR)
        else:
            messages.success(request, f'Solicitação #{saved.pk} enviada. O horário só fica reservado depois da aprovação da administração.')
            return redirect('bookings:booking_detail', pk=saved.pk)
    return render(request, 'bookings/booking_request.html', {'form': form})


def _apply_decision(request, booking, action, success):
    try:
        action(actor=request.user, booking=booking)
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
    return _apply_decision(request, booking, reject_request, f'Solicitação #{booking.pk} recusada.')


@login_required
@require_http_methods(['POST'])
def booking_withdraw(request, pk):
    # visible_bookings: pedido de terceiro responde 404, sem revelar que existe.
    booking = get_object_or_404(visible_bookings(request.user), pk=pk)
    return _apply_decision(request, booking, withdraw_request, f'Solicitação #{booking.pk} retirada.')

