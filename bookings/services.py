"""Toda escrita da aplicação passa por estes serviços transacionais.

Bloqueios de usuário/sala protegem estado ativo/disponível durante a operação.
Exclusion constraints no PostgreSQL protegem intervalos mesmo em INSERT/UPDATE
externos ao serviço. Intervalos são semiabertos [início, fim).
"""
from datetime import datetime, timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from rooms.models import Sala
from .models import EventoReserva, Reserva


def _lock_booking_writes():
    # Serializa as escritas de agenda desta aplicação local. Tomado antes de
    # qualquer lock de linha, evita inversão entre criar, editar e cancelar.
    # As constraints continuam garantindo integridade para outros clientes SQL.
    with connection.cursor() as cursor:
        cursor.execute('SELECT pg_advisory_xact_lock(%s)', [53475253])


def _lock_actor_and_beneficiary(actor, beneficiary_id):
    users = {u.pk: u for u in get_user_model().objects.select_for_update().filter(
        pk__in={actor.pk, beneficiary_id}).order_by('pk')}
    current_actor = users.get(actor.pk)
    if not current_actor or not current_actor.is_administrador:
        raise PermissionDenied('Apenas administradores ativos podem gerenciar reservas.')
    if beneficiary_id not in users:
        raise ValidationError('Responsável não encontrado.')
    return users[beneficiary_id]


def _translate_integrity_error(exc):
    constraint = getattr(getattr(exc.__cause__, 'diag', None), 'constraint_name', '')
    messages = {
        'reserva_sem_conflito_sala': 'Outro pedido reservou esta sala no intervalo informado. Escolha outro horário.',
        'reserva_sem_conflito_usuario': 'O responsável já possui uma reserva ativa neste intervalo.',
        'reserva_fim_apos_inicio': 'O término deve ser estritamente posterior ao início.',
    }
    return ValidationError(messages.get(constraint, 'Não foi possível salvar a reserva. Confira os dados e consulte a agenda novamente.'))


def _snapshot(booking):
    """Valores legíveis da reserva, gravados na trilha de auditoria."""
    return {
        'sala': str(booking.sala), 'usuario': str(booking.usuario), 'data': booking.data.isoformat(),
        'horario_inicio': f'{booking.horario_inicio:%H:%M}', 'horario_fim': f'{booking.horario_fim:%H:%M}',
    }


def save_booking(*, actor, booking=None, **data):
    allowed = {'sala', 'usuario', 'data', 'horario_inicio', 'horario_fim'}
    if set(data) - allowed:
        raise ValidationError('Foram informados campos não permitidos.')
    try:
        with transaction.atomic():
            _lock_booking_writes()
            # Em alterações, ler a versão atual impede reativação por uma tela antiga.
            current = Reserva.objects.select_for_update().get(pk=booking.pk) if booking else Reserva(criada_por=actor)
            beneficiary_id = data.get('usuario', current.usuario if current.usuario_id else None)
            if beneficiary_id is None:
                raise ValidationError('Informe o responsável.')
            beneficiary = _lock_actor_and_beneficiary(actor, beneficiary_id.pk)
            if current.pk and current.status == Reserva.Status.CANCELADA:
                raise ValidationError('Reservas canceladas são preservadas como histórico e não podem ser alteradas.')
            if current.pk and current.status != Reserva.Status.ATIVA:
                raise ValidationError('Somente reservas ativas podem ser alteradas. Aprove ou recuse a solicitação.')
            before = _snapshot(current) if current.pk else None
            for field, value in data.items():
                setattr(current, field, value)
            current.usuario = beneficiary
            if not current.sala_id:
                raise ValidationError('Informe a sala.')
            current.sala = Sala.objects.select_for_update().get(pk=current.sala_id)
            current.full_clean()
            current.save()
            # Mesma transação da reserva: não existe reserva sem evento nem evento sem reserva.
            after = _snapshot(current)
            if before is None:
                operacao, detalhes = EventoReserva.Operacao.CRIACAO, after
            else:
                operacao = EventoReserva.Operacao.ALTERACAO
                detalhes = {k: {'de': before[k], 'para': after[k]} for k in after if before[k] != after[k]}
            EventoReserva.objects.create(reserva=current, responsavel=actor, operacao=operacao, detalhes=detalhes)
            return current
    except IntegrityError as exc:
        # Fora do bloco atomic: o rollback já ocorreu, sem transação quebrada na view.
        raise _translate_integrity_error(exc) from exc


def cancel_booking(*, actor, booking):
    with transaction.atomic():
        _lock_booking_writes()
        current = Reserva.objects.select_for_update().get(pk=booking.pk)
        _lock_actor_and_beneficiary(actor, current.usuario_id)
        if current.status == Reserva.Status.RECUSADA:
            raise ValidationError('Solicitações recusadas já estão encerradas e não ocupam a agenda.')
        if current.status != Reserva.Status.CANCELADA:
            current.status = Reserva.Status.CANCELADA
            current.save(update_fields=['status', 'atualizada_em'])
            EventoReserva.objects.create(reserva=current, responsavel=actor, operacao=EventoReserva.Operacao.CANCELAMENTO)
        return current


def request_booking(*, actor, sala, data, horario_inicio, horario_fim):
    """Usuário ativo pede uma reserva para si. Fica PENDENTE e não ocupa a agenda."""
    horas = settings.SOLICITACAO_ANTECEDENCIA_MINIMA_HORAS
    with transaction.atomic():
        _lock_booking_writes()
        requester = get_user_model().objects.select_for_update().filter(pk=actor.pk, esta_ativo=True).first()
        if requester is None:
            raise PermissionDenied('Apenas contas ativas podem solicitar reservas.')
        agora = timezone.localtime().replace(tzinfo=None, second=0, microsecond=0)
        if data and horario_inicio and datetime.combine(data, horario_inicio) < agora + timedelta(hours=horas):
            raise ValidationError({'horario_inicio': f'Solicite com pelo menos {horas} horas de antecedência do início desejado.'})
        booking = Reserva(
            sala=Sala.objects.select_for_update().get(pk=sala.pk), usuario=requester, criada_por=requester,
            data=data, horario_inicio=horario_inicio, horario_fim=horario_fim, status=Reserva.Status.PENDENTE,
        )
        booking.full_clean()
        booking.save()
        EventoReserva.objects.create(reserva=booking, responsavel=requester, operacao=EventoReserva.Operacao.SOLICITACAO, detalhes=_snapshot(booking))
        return booking


def _decide_request(*, actor, booking, status, operacao):
    try:
        with transaction.atomic():
            _lock_booking_writes()
            current = Reserva.objects.select_for_update().get(pk=booking.pk)
            _lock_actor_and_beneficiary(actor, current.usuario_id)
            if current.status != Reserva.Status.PENDENTE:
                raise ValidationError('Esta solicitação já foi decidida ou encerrada.')
            current.status = status
            if status == Reserva.Status.ATIVA:
                # Revalida tudo no momento da aprovação: sala, responsável, data e conflitos.
                current.sala = Sala.objects.select_for_update().get(pk=current.sala_id)
                current.full_clean()
            current.save(update_fields=['status', 'atualizada_em'])
            EventoReserva.objects.create(reserva=current, responsavel=actor, operacao=operacao)
            return current
    except IntegrityError as exc:
        raise _translate_integrity_error(exc) from exc


def approve_request(*, actor, booking):
    return _decide_request(actor=actor, booking=booking, status=Reserva.Status.ATIVA, operacao=EventoReserva.Operacao.APROVACAO)


def reject_request(*, actor, booking):
    return _decide_request(actor=actor, booking=booking, status=Reserva.Status.RECUSADA, operacao=EventoReserva.Operacao.RECUSA)


def withdraw_request(*, actor, booking):
    """O próprio solicitante desiste de um pedido que ainda aguarda aprovação."""
    with transaction.atomic():
        _lock_booking_writes()
        current = Reserva.objects.select_for_update().get(pk=booking.pk)
        requester = get_user_model().objects.select_for_update().filter(pk=actor.pk, esta_ativo=True).first()
        if requester is None or current.usuario_id != requester.pk:
            raise PermissionDenied('Somente o solicitante pode desistir do próprio pedido.')
        if current.status != Reserva.Status.PENDENTE:
            raise ValidationError('Somente solicitações aguardando aprovação podem ser retiradas.')
        current.status = Reserva.Status.CANCELADA
        current.save(update_fields=['status', 'atualizada_em'])
        EventoReserva.objects.create(reserva=current, responsavel=requester, operacao=EventoReserva.Operacao.CANCELAMENTO)
        return current

