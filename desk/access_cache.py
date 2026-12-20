"""A request-local graph snapshot; reset again after taking the write lock."""
from contextvars import ContextVar
from functools import wraps
CACHE=ContextVar('organization_access_cache',default=None)

def clear():
    cache=CACHE.get()
    if cache is not None:cache.clear()

def cached(name):
    def decorate(function):
        @wraps(function)
        def wrapped(*args):
            cache=CACHE.get()
            if cache is None:return function(*args)
            key=(name,tuple((type(arg).__name__,str(getattr(arg,'id',arg)),str(getattr(arg,'department_id',''))) for arg in args))
            if key not in cache:cache[key]=function(*args)
            return cache[key]
        return wrapped
    return decorate

# Configuration reads (attribute definitions, data restrictions, label overrides, security policy) repeat per row
# while a list renders. They are memoized only for safe methods (GET/HEAD), where the request writes no
# configuration, so a write and a later read in the same request never see a stale value (L1, ADR-047).
READS=ContextVar('configuration_read_cache',default=None)

def read_cached(name):
    def decorate(function):
        @wraps(function)
        def wrapped(*args,**kwargs):
            cache=READS.get()
            if cache is None:return function(*args,**kwargs)
            key=(name,tuple(str(getattr(arg,'id',arg)) for arg in args),tuple(sorted((k,str(v)) for k,v in kwargs.items())))
            if key not in cache:cache[key]=function(*args,**kwargs)
            value=cache[key]
            return list(value) if isinstance(value,list) else dict(value) if isinstance(value,dict) else value
        return wrapped
    return decorate

class AccessCacheMiddleware:
    def __init__(self,get_response):self.get_response=get_response
    def __call__(self,request):
        token=CACHE.set({})
        reads=READS.set({} if request.method in ('GET','HEAD') else None)
        try:return self.get_response(request)
        finally:READS.reset(reads);CACHE.reset(token)
