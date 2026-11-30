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
from django.db.models import Q
from django.utils import timezone

from rooms.models import Sala
from .models import EventoReserva, Notificacao, Reserva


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


def _descricao(booking):
    """Ex.: "Sala 01 em 30/11/2026, M345 (08:50–11:45)"."""
    horario = f'{booking.horario_inicio:%H:%M}–{booking.horario_fim:%H:%M}'
    if booking.horario_ufersa:
        horario = f'{booking.horario_ufersa} ({horario})'
    return f'{booking.sala.nome} em {booking.data:%d/%m/%Y}, {horario}'


def _notificar(destinatario, booking, tipo, mensagem):
    Notificacao.objects.create(destinatario=destinatario, reserva=booking, tipo=tipo, mensagem=mensagem[:300])


def _com_motivo(texto, motivo):
    motivo = (motivo or '').strip().rstrip('.')
    return f'{texto} Motivo: {motivo}.' if motivo else texto


def save_booking(*, actor, booking=None, **data):
    repetir = bool(data.pop('repetir_semanalmente', False))
    data_fim_repeticao = data.pop('data_fim_repeticao', None)
    allowed = {'sala', 'usuario', 'data', 'horario_inicio', 'horario_fim'}
    if set(data) - allowed:
        raise ValidationError('Foram informados campos não permitidos.')
    try:
        with transaction.atomic():
            _lock_booking_writes()
            # Edição de reserva única existente
            if booking is not None:
                current = Reserva.objects.select_for_update().get(pk=booking.pk)
                beneficiary_id = data.get('usuario', current.usuario if current.usuario_id else None)
                if beneficiary_id is None:
                    raise ValidationError('Informe o responsável.')
                beneficiary = _lock_actor_and_beneficiary(actor, beneficiary_id.pk)
                if current.status == Reserva.Status.CANCELADA:
                    raise ValidationError('Reservas canceladas são preservadas como histórico e não podem ser alteradas.')
                if current.status != Reserva.Status.ATIVA:
                    raise ValidationError('Somente reservas ativas podem ser alteradas. Aprove ou recuse a solicitação.')
                before = _snapshot(current)
                dono_anterior = current.usuario
                for field, value in data.items():
                    setattr(current, field, value)
                current.usuario = beneficiary
                if not current.sala_id:
                    raise ValidationError('Informe a sala.')
                current.sala = Sala.objects.select_for_update().get(pk=current.sala_id)
                current.full_clean()
                current.save()
                after = _snapshot(current)
                detalhes = {k: {'de': before[k], 'para': after[k]} for k in after if before[k] != after[k]}
                EventoReserva.objects.create(reserva=current, responsavel=actor, operacao=EventoReserva.Operacao.ALTERACAO, detalhes=detalhes)
                T = Notificacao.Tipo
                if dono_anterior != current.usuario:
                    _notificar(dono_anterior, current, T.RESERVA_CANCELADA, f'A reserva #{current.pk} foi transferida para outra pessoa e não está mais em seu nome.')
                if current.usuario != actor and dono_anterior != current.usuario:
                    _notificar(current.usuario, current, T.RESERVA_REGISTRADA, f'A administração registrou uma reserva para você: {_descricao(current)}.')
                elif current.usuario != actor and detalhes:
                    _notificar(current.usuario, current, T.RESERVA_ALTERADA, f'Sua reserva #{current.pk} foi alterada: {_descricao(current)}.')
                return current

            # Criação de nova reserva (única ou recorrente semanal)
            beneficiary_id = data.get('usuario')
            if beneficiary_id is None:
                raise ValidationError('Informe o responsável.')
            beneficiary = _lock_actor_and_beneficiary(actor, beneficiary_id.pk)
            sala_id = data['sala'].pk if data.get('sala') else None
            if not sala_id:
                raise ValidationError('Informe a sala.')
            sala = Sala.objects.select_for_update().get(pk=sala_id)

            data_inicial = data['data']
            datas = [data_inicial]
            if repetir and data_fim_repeticao:
                proxima = data_inicial + timedelta(days=7)
                while proxima <= data_fim_repeticao:
                    datas.append(proxima)
                    proxima += timedelta(days=7)

            criadas = []
            for dt in datas:
                nova = Reserva(
                    criada_por=actor,
                    sala=sala,
                    usuario=beneficiary,
                    data=dt,
                    horario_inicio=data['horario_inicio'],
                    horario_fim=data['horario_fim'],
                )
                try:
                    nova.full_clean()
                except ValidationError as err:
                    if len(datas) > 1:
                        raise ValidationError(f'Conflito na data {dt:%d/%m/%Y}: {" ".join(err.messages)}')
                    raise
                nova.save()
                EventoReserva.objects.create(reserva=nova, responsavel=actor, operacao=EventoReserva.Operacao.CRIACAO, detalhes=_snapshot(nova))
                criadas.append(nova)

            if beneficiary != actor:
                if len(criadas) == 1:
                    _notificar(beneficiary, criadas[0], Notificacao.Tipo.RESERVA_REGISTRADA, f'A administração registrou uma reserva para você: {_descricao(criadas[0])}.')
                else:
                    _notificar(beneficiary, criadas[0], Notificacao.Tipo.RESERVA_REGISTRADA, f'A administração registrou {len(criadas)} reservas semanais para você na sala {sala.nome} de {datas[0]:%d/%m/%Y} a {datas[-1]:%d/%m/%Y}.')
            # A primeira reserva representa a série; a view usa o total na mensagem.
            criadas[0].total_da_serie = len(criadas)
            return criadas[0]
    except IntegrityError as exc:
        raise _translate_integrity_error(exc) from exc


def cancel_booking(*, actor, booking, motivo=''):
    with transaction.atomic():
        _lock_booking_writes()
        current = Reserva.objects.select_for_update().get(pk=booking.pk)
        _lock_actor_and_beneficiary(actor, current.usuario_id)
        if current.status == Reserva.Status.RECUSADA:
            raise ValidationError('Solicitações recusadas já estão encerradas e não ocupam a agenda.')
        if current.status != Reserva.Status.CANCELADA:
            current.status = Reserva.Status.CANCELADA
            current.save(update_fields=['status', 'atualizada_em'])
            motivo = (motivo or '').strip()[:200]
            EventoReserva.objects.create(reserva=current, responsavel=actor, operacao=EventoReserva.Operacao.CANCELAMENTO, detalhes={'motivo': motivo} if motivo else {})
            if current.usuario_id != actor.pk:
                _notificar(current.usuario, current, Notificacao.Tipo.RESERVA_CANCELADA, _com_motivo(f'Sua reserva #{current.pk} foi cancelada pela administração: {_descricao(current)}.', motivo))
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
        administradores = get_user_model().objects.filter(tipo_perfil='ADMINISTRADOR', esta_ativo=True)
        for admin in administradores:
            _notificar(admin, booking, Notificacao.Tipo.NOVA_SOLICITACAO, f'{requester.nome} pediu {_descricao(booking)}. Aguardando sua decisão.')
        return booking


def _decide_request(*, actor, booking, status, operacao, motivo=''):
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
            motivo = (motivo or '').strip()[:200]
            EventoReserva.objects.create(reserva=current, responsavel=actor, operacao=operacao, detalhes={'motivo': motivo} if motivo else {})
            if status == Reserva.Status.ATIVA:
                _notificar(current.usuario, current, Notificacao.Tipo.SOLICITACAO_APROVADA, f'Sua solicitação #{current.pk} foi aprovada: {_descricao(current)}. A sala está reservada para você.')
            else:
                _notificar(current.usuario, current, Notificacao.Tipo.SOLICITACAO_RECUSADA, _com_motivo(f'Sua solicitação #{current.pk} foi recusada: {_descricao(current)}.', motivo))
            return current
    except IntegrityError as exc:
        raise _translate_integrity_error(exc) from exc


def approve_request(*, actor, booking):
    return _decide_request(actor=actor, booking=booking, status=Reserva.Status.ATIVA, operacao=EventoReserva.Operacao.APROVACAO)


def reject_request(*, actor, booking, motivo=''):
    return _decide_request(actor=actor, booking=booking, status=Reserva.Status.RECUSADA, operacao=EventoReserva.Operacao.RECUSA, motivo=motivo)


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



def reservas_futuras(*, sala=None, usuario=None, data_inicio=None, data_fim=None):
    """Reservas ativas e pedidos pendentes que ainda não começaram, de uma sala ou de um usuário.

    As que já começaram ou terminaram ficam como estão: são histórico.
    """
    agora = timezone.localtime()
    queryset = Reserva.objects.filter(status__in=[Reserva.Status.ATIVA, Reserva.Status.PENDENTE]).filter(
        Q(data__gt=agora.date()) | Q(data=agora.date(), horario_inicio__gte=agora.time().replace(second=0, microsecond=0))
    )
    if sala is not None:
        queryset = queryset.filter(sala=sala)
    if usuario is not None:
        queryset = queryset.filter(usuario=usuario)
    if data_inicio is not None:
        queryset = queryset.filter(data__gte=data_inicio)
    if data_fim is not None:
        queryset = queryset.filter(data__lte=data_fim)
    return queryset.select_related('sala', 'usuario').order_by('data', 'horario_inicio', 'pk')


def encerrar_reservas_futuras(*, actor, motivo, sala=None, usuario=None, data_inicio=None, data_fim=None):
    """Cancela as reservas e recusa os pedidos futuros de uma sala indisponível ou de um usuário desativado.

    Chame dentro da mesma transação que muda a sala ou o usuário. Cada reserva
    ganha um evento com o motivo, e o responsável recebe uma notificação.
    Devolve quantas reservas foram encerradas.
    """
    with transaction.atomic():
        _lock_booking_writes()
        encerradas = list(reservas_futuras(sala=sala, usuario=usuario, data_inicio=data_inicio, data_fim=data_fim).select_for_update(of=('self',)))
        for booking in encerradas:
            pendente = booking.status == Reserva.Status.PENDENTE
            booking.status = Reserva.Status.RECUSADA if pendente else Reserva.Status.CANCELADA
            booking.save(update_fields=['status', 'atualizada_em'])
            operacao = EventoReserva.Operacao.RECUSA if pendente else EventoReserva.Operacao.CANCELAMENTO
            EventoReserva.objects.create(reserva=booking, responsavel=actor, operacao=operacao, detalhes={'motivo': motivo})
            if usuario is None:  # conta desativada não acessa o sistema; não há a quem avisar
                tipo = Notificacao.Tipo.SOLICITACAO_RECUSADA if pendente else Notificacao.Tipo.RESERVA_CANCELADA
                acao = 'recusada' if pendente else 'cancelada'
                nome = 'solicitação' if pendente else 'reserva'
                _notificar(booking.usuario, booking, tipo, _com_motivo(f'Sua {nome} #{booking.pk} foi {acao}: {_descricao(booking)}.', motivo))
        return len(encerradas)


def interditar_sala(*, actor, sala, data_inicio, data_fim, motivo):
    """Fecha a sala só nesse período e encerra as reservas e pedidos dele. Devolve (interdição, quantas encerradas)."""
    from rooms.models import Interdicao

    with transaction.atomic():
        _lock_booking_writes()  # nenhuma reserva nova entra no período enquanto a interdição é criada
        if not get_user_model().objects.filter(pk=actor.pk, tipo_perfil='ADMINISTRADOR', esta_ativo=True).exists():
            raise PermissionDenied('Apenas administradores ativos podem interditar salas.')
        interdicao = Interdicao(sala=sala, data_inicio=data_inicio, data_fim=data_fim, motivo=motivo.strip(), criada_por=actor)
        interdicao.full_clean()
        interdicao.save()
        encerradas = encerrar_reservas_futuras(
            actor=actor, sala=sala, data_inicio=data_inicio, data_fim=data_fim,
            motivo=f'sala interditada {interdicao.periodo} — {interdicao.motivo}',
        )
        return interdicao, encerradas
