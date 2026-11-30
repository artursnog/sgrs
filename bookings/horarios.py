"""Blocos de horário no padrão da UFERSA (M1–M5, T1–T5, N1–N4).

A reserva continua guardando início e término no banco; os blocos são a forma
de escolher esse intervalo na tela. Para mudar um horário, mude só esta tabela.
"""
from collections import namedtuple
from datetime import time

TURNOS = [('M', 'Manhã'), ('T', 'Tarde'), ('N', 'Noite')]


class Bloco(namedtuple('Bloco', 'codigo inicio fim')):
    @property
    def turno(self):
        return self.codigo[0]

    @property
    def rotulo(self):
        return f'{self.codigo} · {self.inicio:%H:%M}–{self.fim:%H:%M}'


BLOCOS = [
    Bloco('M1', time(7, 0), time(7, 55)),
    Bloco('M2', time(7, 55), time(8, 50)),
    Bloco('M3', time(8, 50), time(9, 45)),
    Bloco('M4', time(9, 55), time(10, 50)),
    Bloco('M5', time(10, 50), time(11, 45)),
    Bloco('T1', time(13, 0), time(13, 55)),
    Bloco('T2', time(13, 55), time(14, 50)),
    Bloco('T3', time(14, 50), time(15, 45)),
    Bloco('T4', time(15, 55), time(16, 50)),
    Bloco('T5', time(16, 50), time(17, 45)),
    Bloco('N1', time(18, 50), time(19, 45)),
    Bloco('N2', time(19, 45), time(20, 40)),
    Bloco('N3', time(20, 40), time(21, 35)),
    Bloco('N4', time(21, 35), time(22, 30)),
]
POR_CODIGO = {bloco.codigo: bloco for bloco in BLOCOS}


def intervalo_dos_blocos(codigos):
    """(início, término) de blocos seguidos de um mesmo turno; ValueError caso contrário."""
    blocos = sorted((POR_CODIGO[codigo] for codigo in set(codigos)), key=BLOCOS.index)
    if not blocos:
        raise ValueError('Selecione ao menos um bloco de horário.')
    if len({bloco.turno for bloco in blocos}) > 1:
        raise ValueError('Selecione blocos de um único turno. Para outro turno, faça outra reserva.')
    posicoes = [BLOCOS.index(bloco) for bloco in blocos]
    if posicoes != list(range(posicoes[0], posicoes[0] + len(posicoes))):
        raise ValueError('Selecione blocos seguidos (por exemplo M3, M4 e M5). Para horários separados, faça uma reserva para cada.')
    return blocos[0].inicio, blocos[-1].fim


def blocos_do_intervalo(inicio, fim):
    """Códigos que formam exatamente esse intervalo, ou [] se ele não segue os blocos."""
    codigos, dentro = [], False
    for bloco in BLOCOS:
        if bloco.inicio == inicio:
            dentro = True
        if dentro:
            codigos.append(bloco.codigo)
            if bloco.fim == fim:
                try:
                    intervalo_dos_blocos(codigos)
                except ValueError:
                    return []
                return codigos
    return []


def notacao(inicio, fim):
    """Notação da UFERSA, como "M345", ou None se o intervalo não segue os blocos."""
    codigos = blocos_do_intervalo(inicio, fim)
    return codigos[0][0] + ''.join(codigo[1:] for codigo in codigos) if codigos else None


def ocupados(intervalos):
    """Códigos dos blocos que se sobrepõem a algum (início, término) da lista."""
    return [b.codigo for b in BLOCOS if any(inicio < b.fim and b.inicio < fim for inicio, fim in intervalos)]
