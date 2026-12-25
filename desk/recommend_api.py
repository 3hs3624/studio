"""REST endpoints for recommendations on incidents and service requests (AI-01, ADR-051)."""
from .api import endpoint, command, query
from . import services as s, recommend as rec


@endpoint(['GET', 'POST'])
def recommendations(request, id):
    """GET: current recommendations with score and reasons. POST: adopt or dismiss one (rec_feedback)."""
    if request.method == 'POST': return command(request, 'rec_feedback', str(id))
    key, t = rec.load(request.actor, id)
    result = rec.recommend(request.actor, key, t)
    result['feedback'] = [rec.feedback_data(f) for f in rec.history(t)]
    return result


@endpoint(['GET'])
def at_registration(request):
    """Similar records and knowledge for the text typed on a registration screen (U-04)."""
    params = query(request, ['object', 'text'])
    return rec.at_registration(request.actor, params.get('object') or 'INCIDENT', (params.get('text') or '').strip()[:2000])


@endpoint(['GET'])
def stats(request):
    params = query(request, ['days'])
    try: days = int(params.get('days') or 90)
    except ValueError: days = 0
    if not 1 <= days <= 730: s.fail('INVALID_FIELD', 'days는 1~730입니다.')
    return rec.stats(request.actor, days)
