"""Local static server that understands clean course URLs.

Python's http.server would otherwise return 404 for clean course URLs.
Cloudflare Pages rewrites /thucourse/course/<sqid> to the extensionless
/thucourse/course route, which Pages serves from course.html. This handler
does the same locally so the address bar can stay clean during preview.
"""

import os
import re
import sys
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

WEB_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COURSE_PATH = re.compile(r"^/thucourse/course(?:/\d+/?|/?)$")


class CourseURLHandler(SimpleHTTPRequestHandler):
    def _rewrite_clean_path(self):
        path, _, query = self.path.partition("?")
        if COURSE_PATH.match(path):
            self.path = "/thucourse/course.html"
            if query:
                self.path += "?" + query

    def do_GET(self):
        self._rewrite_clean_path()
        return super().do_GET()

    def do_HEAD(self):
        self._rewrite_clean_path()
        return super().do_HEAD()


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8080
    handler = partial(CourseURLHandler, directory=WEB_ROOT)
    url = f"http://127.0.0.1:{port}/thucourse/"
    with ThreadingHTTPServer(("127.0.0.1", port), handler) as httpd:
        print(f"Serving {WEB_ROOT} at {url}", flush=True)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
