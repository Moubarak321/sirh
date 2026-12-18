from .context import RequestContext, reset_context, set_context


def client_ip(request):
    # Derrière un reverse proxy interne, configurer le proxy pour fixer X-Forwarded-For ; sinon REMOTE_ADDR.
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")


class RequestContextMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        ctx = RequestContext(user=request.user, ip=client_ip(request))
        token = set_context(ctx)
        request.request_id = ctx.request_id
        try:
            return self.get_response(request)
        finally:
            reset_context(token)
