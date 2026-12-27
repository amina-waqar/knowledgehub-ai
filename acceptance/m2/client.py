"""Thin API client for the acceptance harness (synthetic accounts only)."""
import requests

BASE = "http://127.0.0.1:8765"


class Client:
    def __init__(self, username, password, email=None):
        self.username, self.password = username, password
        self.email = email or f"{username}@example.com"
        self.token = None
        self.ws = None

    def h(self, ws=True):
        h = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        if ws and self.ws:
            h["X-Workspace-Id"] = str(self.ws)
        return h

    def signup(self, invite=None):
        body = {"username": self.username, "email": self.email, "password": self.password}
        if invite:
            body["invite_code"] = invite
        return requests.post(BASE + "/auth/signup", json=body)

    def login(self):
        r = requests.post(BASE + "/auth/login", json={"username": self.username, "password": self.password})
        if r.ok:
            self.token = r.json()["access_token"]
            ws = requests.get(BASE + "/me", headers=self.h(False)).json()
            self.me = ws
        return r

    def upload(self, title, name, text, content_type="text/plain"):
        return requests.post(BASE + "/admin/upload", headers=self.h(), data={"title": title},
                             files={"file": (name, text.encode(), content_type)})

    def incident(self, title, description, started_at=None):
        body = {"title": title, "description": description}
        if started_at:
            body["started_at"] = started_at
        return requests.post(BASE + "/incidents", headers=self.h(), json=body)

    def evidence(self, iid):
        return requests.get(f"{BASE}/incidents/{iid}/evidence", headers=self.h())

    def ask(self, iid, question):
        return requests.post(f"{BASE}/incidents/{iid}/ask", headers=self.h(), data={"question": question}, timeout=900)
