import pathlib
import re
import sys

compose = pathlib.Path("/opt/forgejo/docker-compose.yml")
text = compose.read_text()
for name in ("hub", "egress-proxy", "map-claude"):
    m = re.search(rf"^  {re.escape(name)}:\n(?:    .*\n|\n)*?    container_name: {re.escape(name)}\n", text, re.M)
    if not m:
        sys.exit("service not found: " + name)
    if "profiles: [projectmap]" in text[m.start():m.end() + 200]:
        continue
    text = text[:m.end()] + "    profiles: [projectmap]\n" + text[m.end():]
compose.write_text(text)
print("compose: hub, egress-proxy, map-claude moved to profile projectmap")

caddy = pathlib.Path("/opt/forgejo/Caddyfile")
text = caddy.read_text()
s = text.index("review.example.com {")
e = text.index("\n}\n", s) + 3
block = text[s:e]
review = block[block.index("\thandle /review* {"):block.index("\thandle /oauth2/* {")]
r1 = block.index("\thandle /oauth2/* {")
oauth = block[r1:block.index("\thandle {\n", r1)]
head = block[:block.index("\t@agent {")]
new = head + review + oauth + "\thandle {\n\t\trespond \"Not found\" 404\n\t}\n}\n"
caddy.write_text(text[:s] + new + text[e:])
print("caddy: git1 now serves only /review and /oauth2")
