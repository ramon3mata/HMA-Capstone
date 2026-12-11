"""HTTP transport for requests that must never forward credentials on redirects."""
from urllib import request


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def urlopen_no_redirect(req, *, timeout):
    return request.build_opener(NoRedirect).open(req, timeout=timeout)
