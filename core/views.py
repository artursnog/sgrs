from django.shortcuts import render


def permission_denied(request, exception):
    return render(request, 'errors/error.html', {'code': 403, 'message': 'Você não tem permissão para esta operação.'}, status=403)


def page_not_found(request, exception):
    return render(request, 'errors/error.html', {'code': 404, 'message': 'Página não encontrada.'}, status=404)


def server_error(request):
    return render(request, 'errors/error.html', {'code': 500, 'message': 'Falha temporária. Não foi possível concluir a operação; tente novamente.'}, status=500)
