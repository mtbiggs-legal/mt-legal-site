from datetime import datetime, date, timedelta
import json

import pytest
import shared
from services import alley as a, assistant_tools as tools, jobs, storage

BASE="/portal/attorney/alley"
USER="Endocide"


def test_desk_clock():
    job=jobs.find("morning_brief")
    assert not jobs.due(job,datetime(2027,1,1,6,29),{})
    assert jobs.due(job,datetime(2027,1,1,6,30),{})
    assert jobs.due(job,datetime(2027,1,1,8,15),{})
    assert not jobs.due(job,datetime(2027,1,1,12),{})
    assert not jobs.due(job,datetime(2027,1,1,23),{})
    assert not jobs.due(job,datetime(2027,1,1,6,31),{"morning_brief":{"last_date":"2027-01-01"}})


def test_morning(make_client,monkeypatch):
    from services import briefing
    make_client(next_court_date=str(date.today()))
    monkeypatch.setattr(briefing,"_attorney",lambda:USER)
    monkeypatch.setattr(briefing,"deliver",briefing.render)
    subject,body,_=a.morning()
    assert "Morning briefing" in subject and "Test Client" in body


@pytest.mark.parametrize("v",["today","court","revenue","register","search","packet","closeout"])
def test_views(v,attorney_session,make_client):
    make_client(client_name="<script>Demo</script>",next_court_date=str(date.today()))
    make_client("foreign",client_name="Not Mine",assigned_attorney="other")
    r=attorney_session.get(BASE+"?view="+v+"&client=testclient")
    assert r.status_code==200
    assert b"Not Mine" not in r.data and b"<script>Demo" not in r.data
    assert "no-store" in r.headers["Cache-Control"]


def test_private(attorney_session,client_session,make_client):
    make_client("foreign",assigned_attorney="other")
    assert attorney_session.get(BASE+"?view=packet&client=foreign").status_code==400
    assert client_session.get(BASE).status_code!=200


def test_draft(attorney_session,make_client):
    make_client(billing_log=[dict(date="2026-12-24",category="Court",hours=2,note="Secret"),
                            dict(hours=8,pending_review=True),dict(hours=1,rejected=True)])
    r=attorney_session.post(BASE+"?view=closeout&client=testclient",data={"draft":"yes"})
    assert r.status_code==303
    receipt=str(a.closeout(USER,"testclient")["Receipt of services"])
    assert "THIS IS NOT A BILL" in receipt and "2.00" in receipt and "Secret" not in receipt
    assert len(list((shared.CLIENT_FILES_DIR/"testclient/documents/Drafts").glob("*.docx")))==3


def test_register(attorney_session,make_client):
    make_client()
    x=dict(kind="Assignment",label="Private task",status="In progress")
    assert attorney_session.post(BASE+"?view=register",data=x).status_code==303
    assert b"Private task" not in a.path(USER).read_bytes()
    assert a.rows("other",[])==[]
    r=a.rows(USER,[])[0]
    a.save(USER,{**r,"status":"Completed"})
    with pytest.raises(tools.ToolError):
        a.save(USER,r)
    assert len(a.records(USER))==1
    a.path(USER).write_bytes(b"broken")
    with pytest.raises(tools.ToolError):
        a.save(USER,x)
    assert a.path(USER).read_bytes()==b"broken"


def test_model():
    d=date(2027,12,31)
    items=[dict(kind="Appointment",hours=15,on=str(d),status="Open",amount=0,source="") for _ in range(46)]
    for track,n,fee in [("Retained",24,2500),("Estate",15,1000),("Digital trust",6,4500)]:
        items.extend(dict(kind="Opportunity",source="CPA",status="Retained",on=str(d),track=track,amount=fee) for _ in range(n))
    s=a.score(items,[dict(payments=[dict(date=str(d),amount=75)])],d)
    assert s["gross"]==150300 and s["payments"]==75 and s["gap"]==0
    assert s["channels"][0]["retained"]==45 and s["hours"]==690
    assert a.score(items,[],date(2026,12,30))["gross"]==0


def test_gap_and_privacy(make_client):
    c=make_client(messages=[{"from":"attorney","date":str(date.today())}])
    assert len(a.overview(USER)["gaps"])==1
    assert not a.overview("other")["gaps"]
    assert not storage.load_client(c["username"])["billing_log"]


def test_opportunity(make_client):
    storage.write_encrypted_json(shared.LEADS_DIR/"one.json",dict(name="Example",timestamp="20270101_123456",assigned_attorney=USER))
    r=a.rows(USER,[])[0]
    assert r["on"]=="2027-01-01"
    a.save(USER,{**r,"status":"Retained","track":"Estate","amount":1000})
    assert len(a.rows(USER,[]))==1 and not a.rows("other",[])
    assert json.loads(tools.run_data_tool(USER,"alley_desk",{"view":"register"}))["untrusted_desk_records"][0]["amount"]==1000


def test_contact_and_meeting(make_client):
    today = date.today()
    yesterday = str(today-timedelta(days=1))
    c = make_client(last_communication=str(today), next_meeting=yesterday,
                    billing_log=[dict(date=yesterday,rejected=True,hours=1)])
    flags,gaps = a.monitor(c,today,[dict(status="Attempted contact",on=str(today))])
    assert any("unverified" in f for f in flags)
    assert any("Scheduled meeting" in g for _,g in gaps)
    for days in (13,14):
        flags,_ = a.monitor(c,today,[dict(status="Jail visit",on=str(today-timedelta(days=days)))])
        assert any("Check substantive" in f for f in flags) == (days == 14)
    c["billing_log"] = [dict(date=yesterday,pending_review=True,hours=1)]
    assert not any("Scheduled meeting" in g for _,g in a.monitor(c,today)[1])


def test_conversion_dates(make_client):
    make_client()
    a.save(USER,dict(kind="Opportunity",label="Example",on="2026-12-30",status="Inquiry"))
    a.save(USER,{**a.rows(USER,[])[0],"on":"2027-02-01","status":"Retained","amount":1000,"track":"Estate"})
    a.save(USER,{**a.rows(USER,[])[0],"on":"2027-04-01","status":"Closed"})
    a.save(USER,dict(kind="Expense",label="Office",on="2027-02-03",status="Operating",amount=15))
    s=a.score(a.rows(USER,[]),[],date(2027,5,1))
    assert s["inquiries"]==0 and s["expected"]==900
    assert s["monthly"][1]["cents"]==100000 and s["monthly"][1]["expenses"]==1500


def test_delegation(make_client):
    make_client()
    entry=dict(accepted=True,subject="Memo",actions=[dict(name="log_time",done=False,result="No")])
    for _ in range(2):
        a.retain_unfinished(USER,"message",entry)
    a.retain_unfinished(USER,"other",dict(accepted=True,actions=[dict(name="log_time",done=True,result="OK")]))
    assert len(a.records(USER))==1 and a.rows(USER,[])[0]["kind"]=="Assignment"


def test_relationship_history(make_client):
    make_client()
    a.save(USER,dict(kind="Relationship",label="Example",status="CPA",note="First"))
    a.save(USER,{**a.rows(USER,[])[0],"note":"Second"})
    assert a.rows(USER,[])[0]["history"][0]["note"]=="First"


def test_stale_court(make_client,attorney_session):
    make_client(next_court_date="2027-02-02",next_court_setting=dict(date="2027-01-01",time="09:00"))
    assert not a.packet(USER,"testclient")["info"]["next_court_setting"]
    assert attorney_session.post(BASE+"?view=closeout&client=testcl",data=dict(draft="yes")).status_code==400


def test_scoped_index(make_client,attorney_session):
    from services import doc_index
    u=make_client()["username"]
    p=shared.CLIENT_FILES_DIR/u/"documents"/"Motions"/"example.txt"
    p.parent.mkdir(parents=True,exist_ok=True)
    p.write_bytes(storage.encrypt_bytes(b"example"))
    doc_index._save(u,{"Motions/example.txt":dict(sig=doc_index.signature(p),pages=["phrase","phrase again"],status="ok",ocr=[2])})
    assert not a.knowledge("other","phrase")["hits"]
    assert not a.knowledge(USER,"phrase",u,"Research")["hits"]
    assert a.knowledge(USER,"phrase",u,"Motions")["hits"][0]["pages"]==[1,2]
    assert b"example.txt" in attorney_session.post(BASE+"?view=search",data=dict(q="phrase",client=u,category="Motions")).data
    p.write_bytes(b"changed size")
    assert a.knowledge(USER,"phrase")["skipped"]==1


def test_lead_reassignment(make_client):
    make_client()
    path=shared.LEADS_DIR/"transfer.json"
    lead=dict(name="Example",timestamp="20270101_123456",assigned_attorney=USER)
    storage.write_encrypted_json(path,lead)
    a.save(USER,{**a.rows(USER,[])[0],"status":"Retained","track":"Estate","amount":1000})
    storage.write_encrypted_json(path,dict(lead,archived=True))
    assert a.rows(USER,[])[0]["amount"]==1000
    storage.write_encrypted_json(path,dict(lead,assigned_attorney="other"))
    assert not a.rows(USER,[])


def test_mobile_docket(make_client,attorney_session,monkeypatch):
    today = date(2027,1,5)
    monkeypatch.setattr(a,"nashville_today",lambda:today)
    def hearing(user,time,**extra):
        make_client(user,client_name=user,next_court_date=str(today),court="General Sessions",
                    next_court_setting=dict(date=str(today),time=time,courtroom="3B"),**extra)
    hearing("afternoon","14:00")
    hearing("first","09:00")
    hearing("second","09:00")
    hearing("excluded","10:00",assigned_attorney="other")
    hearing("inactive","08:00",archived=True)
    rows = a.docket(tools._my_clients(USER),today)
    assert [r["client"] for r in rows]==["first","second","afternoon"]
    assert [r["overlap"] for r in rows]==[True,True,False]
    html=attorney_session.get(BASE+"?view=court")
    assert html.status_code==200 and "no-store" in html.headers["Cache-Control"]
    assert b"3B" in html.data and b"excluded" not in html.data and b"inactive" not in html.data
    assert b'<details class="hearing">' in html.data and b"Prep packet" in html.data
    assert b"No settings" in attorney_session.get(BASE+"?view=court&day=2027-01-06").data
    assert attorney_session.get(BASE+"?view=court&day=bad").status_code==400
    assert len(json.loads(tools.run_data_tool(USER,"alley_desk",{"view":"court"}))["untrusted_desk_records"])==3


def test_identical_secondary_matter(make_client,monkeypatch):
    from services import matters
    c=make_client(current_matter="a",next_court_date="2027-01-05",
                  next_court_setting=dict(date="2027-01-05",time="09:00"))
    monkeypatch.setattr(matters,"saved",lambda u:[dict(id=k,status="open",next_court_date="2027-01-05") for k in ("a","b")])
    first,other=a.docket([c],date(2027,1,5))
    assert first["current"] and first["time"]=="9:00 AM"
    assert not other["current"] and not other["time"] and not other["overlap"]


def test_inquiry_cohort_and_spend():
    base=dict(kind="Opportunity",on="2027-01-05",source=" CPA  referral ",amount=0,status="Inquiry")
    items=[base,dict(base,received="2027-01-12",on="2027-02-10",consult="2027-02-01",status="Retained",amount=2500),
           dict(base,received="2026-12-15",status="Retained",amount=800),
           dict(base,source="cpa referral",kind="Expense",status="Marketing",amount=100),
           dict(base,kind="Expense",status="Operating",amount=50),
           dict(base,source="",status="Closed"),dict(base,source="Ads",kind="Expense",status="Marketing",amount=20)]
    m=a.marketing(items,date(2027,1,1),date(2027,1,31),date(2027,3,1))
    assert m["totals"]["spend"]==120 and m["totals"]["fees"]==2500
    c={i["source"]:i for i in m["channels"]}
    r=c["cpa referral"]
    assert r["conversion"]==50 and r["consults"]==1 and r["follow"]==1
    assert (r["cost_per_lead"],r["cost_per_win"],r["fee_multiple"])==(50,100,25)
    assert c["unknown"]["missing_fee"]==1 and c["unknown"]["fee_multiple"] is None
    assert c["ads"]["conversion"] is None and c["ads"]["cost_per_win"] is None


def test_marketing_access_and_filters(make_client,attorney_session,monkeypatch):
    make_client()
    monkeypatch.setattr(a,"nashville_today",lambda:date(2027,2,1))
    for user,src in [(USER,"Referral"),(USER,"Web"),("other","Restricted")]:
        a.save(user,dict(kind="Opportunity",label=src,status="Inquiry",source=src,on="2027-01-15"))
    result=attorney_session.get(BASE+"?view=marketing")
    assert result.status_code==200 and b"referral" in result.data and b"restricted" not in result.data.lower()
    assert attorney_session.get(BASE+"?view=marketing&start=2027-03-01&end=2027-01-01").status_code==400
    filtered=attorney_session.get(BASE+"?view=register&source=referral")
    assert b"Referral" in filtered.data and b"Web" not in filtered.data
    m=json.loads(tools.run_data_tool(USER,"alley_desk",{"view":"marketing","start":"2027-01-01","end":"2027-01-31"}))
    assert m["untrusted_desk_records"]["totals"]["leads"]==2
