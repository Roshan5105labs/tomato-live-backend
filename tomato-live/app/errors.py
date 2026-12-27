class APIError(Exception):
    def __init__(self, status, code, message, *, headers=None):
        self.status, self.code, self.message = status, code, message
        self.headers = headers

def fail(status, code, message, *, headers=None):
    raise APIError(status, code, message, headers=headers)
