"""A hotel's line for its guests through the box's own RapidPro: the address and the key of the hotel app as globals,
the flow that carries messages to it and back, and the trigger that starts it. Idempotent; prints no secrets.

The flow holds no words and no rules: the hotel app (hospitality_pms) reads what the guest wrote and answers with the
next message. Two ways to start it:
  LINE_WORDS empty    every message of the workspace, for a number that belongs to the hotel;
  LINE_WORDS="a b"    only these words, and only from the members of LINE_GROUP, for a trial on a shared number.
It never takes a word or a line that another flow answers: it stops and says which.

Run on the box as the RapidPro user, from the RapidPro tree:
  LINE_ORG="<hotel>" LINE_FLOW_FILE=/path/hotel_line_flow.json HOTEL_LINE_URL=<address of the app's talk call> \
  HOTEL_LINE_KEY="<channel code>:<key>" .venv/bin/python manage.py shell < hotel_line_workspace.py
"""
import hashlib
import json
import os

from django.conf import settings
from django.db import transaction

from temba.contacts.models import ContactGroup
from temba.flows.models import Flow
from temba.globals.models import Global
from temba.orgs.models import Org, OrgRole
from temba.triggers.models import Trigger
from temba.users.models import User


def live(qs):
    """Rows that are not soft-deleted, whichever way the installed release marks them: the web app is moving
    from `is_active` to `deleted_on` one model at a time (workspaces first), and this runs on boxes on either side."""
    names = {f.name for f in qs.model._meta.concrete_fields}
    if "is_active" in names:
        return qs.filter(is_active=True)
    return qs.filter(deleted_on=None) if "deleted_on" in names else qs


def stop(why):
    print(f"HOTEL-LINE-REFUSED {why}")
    raise SystemExit(1)


def set_global(org, user, key, name, value):
    kept = live(Global.objects.filter(org=org, key=key)).first()
    if kept is None:
        Global.get_or_create(org, user, key, name, value)
        return "created"
    if kept.value == value:
        return "unchanged"
    kept.value = value
    kept.save(update_fields=("value",))
    return "updated"


ORG = os.environ["LINE_ORG"]
TZ = os.environ.get("LINE_TZ") or "America/Port-au-Prince"
FLOW_FILE = os.environ["LINE_FLOW_FILE"]
WORDS = os.environ.get("LINE_WORDS", "").lower().split()
GROUP = os.environ.get("LINE_GROUP", "").strip()
URL, KEY = os.environ.get("HOTEL_LINE_URL", ""), os.environ.get("HOTEL_LINE_KEY", "")
SITE = os.environ.get("LINE_SITE") or f"https://{settings.HOSTNAME}"

if not (URL and ":" in KEY):
    stop("the address of the hotel app and its key are needed")
if WORDS and not GROUP:
    stop("words without a group would answer everybody who writes them")

FLOW = open(FLOW_FILE, "rb").read()
export = json.loads(FLOW)
flow_name = export["flows"][0]["name"]

user = User.objects.filter(is_superuser=True, is_active=True).exclude(email="system").order_by("id").first()
if not user:
    stop("no superuser to own the workspace")

org = live(Org.objects.filter(name=ORG)).first()
if org is None and WORDS:
    stop(f"no workspace is called {ORG}")

# Checked before anything is written: creating a trigger archives the ones it collides with.
others = live(Trigger.objects.filter(org=org, is_archived=False)).exclude(flow__name=flow_name) if org else Trigger.objects.none()
if WORDS:
    taken = sorted({w for t in others.filter(trigger_type=Trigger.TYPE_KEYWORD) for w in (t.keywords or []) if w in WORDS})
    if taken:
        stop(f"another flow answers {', '.join(taken)}")
elif others.filter(trigger_type=Trigger.TYPE_CATCH_ALL).exists():
    stop("another flow answers every message of this workspace")

made_org = org is None
if made_org:
    with transaction.atomic():
        org = Org.objects.create(name=ORG, timezone=TZ, date_format=Org.DATE_FORMAT_DAY_FIRST, language=settings.DEFAULT_LANGUAGE,
                                 flow_languages=["eng"], slug=Org.get_unique_slug(ORG), created_by=user, modified_by=user)
        org.add_user(user, OrgRole.ADMINISTRATOR)
        org.initialize(sample_flows=False)      # the system groups and fields, none of the sample flows

# The globals first: the import has mailroom check the flow against what the workspace holds by then.
url_state = set_global(org, user, "hotel_line_url", "Hotel line url", URL)
key_state = set_global(org, user, "hotel_line_key", "Hotel line key", KEY)

# The flow follows the file, and is written again only when the file has changed.
flow = live(org.flows.filter(name=flow_name)).first()
flow_state = set_global(org, user, "hotel_line_flow", "Hotel line flow", hashlib.sha256(FLOW).hexdigest()[:16])
if flow is None or flow_state != "unchanged":
    org.import_app(export, user, site=SITE)
    flow = live(org.flows.filter(name=flow_name)).first()
    flow_state = "imported"

group, made_group = None, False
if WORDS:
    group = live(ContactGroup.objects.filter(org=org, name=GROUP)).first()
    if group is None:
        group, made_group = ContactGroup.create_manual(org, user, GROUP), True

kind = Trigger.TYPE_KEYWORD if WORDS else Trigger.TYPE_CATCH_ALL
wanted = (kind, sorted(WORDS), [group.id] if group else [])
trigger = None
for mine in live(Trigger.objects.filter(org=org, flow=flow, is_archived=False)):
    if trigger is None and (mine.trigger_type, sorted(mine.keywords or []), [g.id for g in mine.groups.all()]) == wanted:
        trigger = mine
    else:
        mine.archive(user)
made_trigger = trigger is None
if made_trigger:
    extra = {"groups": [group], "keywords": WORDS, "match_type": Trigger.MATCH_FIRST_WORD} if WORDS else {}
    trigger = Trigger.create(org, user, kind, flow, **extra)

print(f"HOTEL-LINE-WORKSPACE org={org.id} created={made_org} url={url_state} key={key_state} flow={flow_state} "
      f"issues={flow.has_issues} group={'new' if made_group else 'kept' if group else 'none'} trigger={'new' if made_trigger else 'kept'}")
