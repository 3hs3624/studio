"""내려받기 기록 (C-36, ADR-078): every file with a list or a report that leaves the product leaves a row here."""


def record(person, target, label, count, request=None):
    from .models import DownloadLog
    from .security_policy import client_ip
    request = request or getattr(person, '_request_context', None)
    return DownloadLog.objects.create(organization=person.organization, actor=person, target=target[:60], label=label[:200], count=count, client_ip=(client_ip(request) or None) if request else None)


def query(organization, since, until, user=''):
    from .models import DownloadLog
    rows = DownloadLog.objects.filter(organization=organization, created_at__gte=since, created_at__lt=until)
    if user: rows = rows.filter(actor__user__username__icontains=user)
    return rows.select_related('actor__user').order_by('-created_at', '-id')
