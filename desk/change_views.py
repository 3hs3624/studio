"""Status, type and risk labels for problem, change and release management.

The screens themselves are generated from the PROBLEM, CHANGE and RELEASE specs in app_runtime (ADR-017).
"""

STATUS_LABELS = {
    'RETURNED': '반려됨',     'NEW': '접수', 'ANALYSIS': '원인 분석', 'KNOWN_ERROR': '해결', 'RESOLVED': '해결 · 재발 관찰', 'CLOSING': '종료 · 확인 중', 'CLOSED': '종료', 'CANCELLED': '취소',
    'DRAFT': '접수', 'ASSESSMENT': '변경계획', 'APPROVAL': '변경 승인', 'SCHEDULED': '처리', 'IMPLEMENTING': '처리 · 작업 중',
    'POST_APPROVAL': '사후 결재', 'REVIEW': '사후검토', 'REJECTED': '반려', 'PLANNING': '계획', 'BUILD': '빌드', 'DEPLOYMENT': '배포',
    'TESTING': '시험', 'DEPLOY_APPROVAL': '배포 승인', 'DEPLOY_REVIEW': '배포 검토',
}
TYPE_LABELS = {'STANDARD': '단순', 'NORMAL': '일반', 'EMERGENCY': '긴급', 'REGULAR': '정기'}  # 단순 = ITIL standard (pre-authorised) change
RISK_LABELS = {'LOW': '낮음', 'MEDIUM': '보통', 'HIGH': '높음'}
