"""services/engagement_letters.py — the wording of every engagement letter, in one format.

The attorney's model (2026-12-29): a plain, formal letter in numbered sections with bold
run-in titles, bullets for lists, a line for the client to initial beside the terms that
matter most (a nonrefundable fee, a limited scope), and a client acknowledgment at the end.
Each letter type keeps the terms its rule calls for (RPC 1.2(c), 1.5(c), 1.5(f), trust money).

A section is [key, title, blocks]; a block is (kind, text) with kind in
  p  paragraph     b  bullet     o  option to initial     i  statement to initial
**bold** marks emphasis. {s:fee} becomes the number of the section with that key.
services/letter_docx.py lays the result out as a Word document.
"""

import re

import shared
from services.letter_docx import contact_email

BLANK = "[_____]"
AI_TITLE = "Commercial AI tools"


def p(text):
    return ("p", text)


def b(text):
    return ("b", text)


def _bullets(text: str) -> list:
    """"a; b; and c" -> one bullet each, ending as the model letter does."""
    parts = [re.sub(r"(?i)^and\s+", "", s.strip()) for s in text.split(";")]
    parts = [s for s in parts if s]
    last = len(parts) - 1
    return [b(s + ("." if i == last else "; and" if i == last - 1 else ";")) for i, s in enumerate(parts)]


INTRO = ("Thank you for choosing Madison T. Biggs, Attorney at Law, practicing as MT Legal (\"the Firm\"). This letter "
         "sets out the terms on which the Firm will represent you. Please read it carefully, ask me about anything that "
         "isn't clear, and sign it only when you understand it.")
YOUR_LAWYER = p("Madison T. Biggs will be your lawyer.")
RESULTS = ["results", "Results", [p(
    "I will take reasonable steps to protect your rights and give you my honest view of your matter, but I cannot "
    "promise any result. Anything I say about possible outcomes is my professional opinion only.")]]
PAPERS = ["deadlines", "Deadlines", [p(
    "Some options are available only for a short time. Give me every paper you have received about this matter right "
    "away. If a deadline has already passed, I will tell you which options remain.")]]
FILES = ["files", "Files", [p(
    "The Firm will keep your file for at least five years after the matter ends and may then destroy it. You may ask "
    "for a copy at any time.")]]
ENTIRE = ["entire", "Entire agreement", [p(
    "This letter is our whole agreement. Any change must be in writing and signed by both of us. Tennessee law "
    "governs it.")]]

# The nonrefundable-fee paragraphs (Tenn. RPC 1.5(f)): used as they are in every flat-fee letter.
NONREFUNDABLE = (
    "The flat fee, and each payment of it, is **earned by the Firm when it is paid and is nonrefundable**. By paying "
    "it, you are paying the Firm to commit to your case and set aside time for it, not for a particular number of "
    "hours. The Firm will deposit it in its own operating account, not a client trust account. Rule 1.5(f) of the "
    "Tennessee Rules of Professional Conduct permits a nonrefundable fee when it is agreed to in a writing, signed by "
    "the client, that explains what the parties intend about the nature and amount of the fee.",
    "If you decide to end the representation, the fee is not refunded except as the Tennessee Rules of Professional "
    "Conduct require. Every fee must be reasonable, so you may be entitled to a refund of any part that it would be "
    "unreasonable for the Firm to keep in light of the work performed. If the Firm withdraws or becomes unable to "
    "complete the work, the Firm will refund any part of the fee that has not been earned.",
)
LATE_PAYMENT = ("If you choose to pay in more than one payment and a payment is not made when due, the Firm may stop all "
                "work except what is needed to protect your interests and may ask the court for permission to withdraw.")

# Drafted for the attorney's review. It doesn't limit the firm's own liability, which RPC 1.8(h) restricts.
AI_USE = (
    "Your communications with me are confidential, and the attorney-client privilege generally protects them. Those "
    "protections can be lost if you share the information with someone else, and a commercial artificial intelligence "
    "(AI) service, including a large language model such as ChatGPT, Gemini or Claude, can count as someone else. "
    "These services are run by other companies, which may keep, review, or be required to turn over what you enter.",
    "Do not enter our communications, my advice, documents I prepare for you, or confidential facts about your matter "
    "into any commercial AI service. If you do, you do so voluntarily and against my advice. It may be treated as "
    "**your own voluntary breach of the confidentiality of our communications**, may waive the attorney-client "
    "privilege, and may allow an opposing party to obtain what you entered and what the service produced. The Firm "
    "cannot undo a disclosure you choose to make, and it may harm your matter.",
    "If you have already used an AI service for this matter, or are not sure whether a tool is safe to use, tell me "
    "before you go further. This section does not change the Firm's own duty to keep your information confidential.",
)


# ── Sections several letters share ───────────────────────────────────────────

def _options(x: dict) -> list:
    return [("o", f"Option {i}: {o.rstrip('.')}.") for i, o in enumerate(x["options"], 1)]


def _initial_fee(x: dict) -> tuple:
    amount = "" if x["options"] and x["flat_full"] == BLANK or x["two_ways"] else f"{x['flat_full']} "
    return ("i", f"I understand that the {amount}flat fee is earned when paid and is nonrefundable.")


def _conflicts(x: dict) -> list:
    if x["conflicts"]:
        text = f"The Firm has checked for conflicts of interest using the names you gave us: {x['conflicts']}."
    elif x["checked"]:
        text = "The Firm has checked for conflicts of interest using the names you gave us."
    else:
        text = "The Firm checks for conflicts of interest using the names you give us."
    return ["conflicts", "Conflicts", [p(text + " Tell me right away if anyone else is involved.")]]


def _communication() -> list:
    return ["communication", "Communication", [p(
        f"You can reach me at {shared.FIRM_PHONE_DISPLAY} or {contact_email()}, and I will respond within two business "
        "days. Email and text are not perfectly private, so tell me if you would rather we talk by phone.")]]


def _withdrawal(why: str) -> list:
    return ["withdrawal", "Withdrawal", [p(
        f"The Firm may withdraw for the reasons the Rules of Professional Conduct allow, including if {why}. "
        "Withdrawing from a pending case needs the court's permission.")]]


def _more_work(than: str = "Section {s:scope}") -> list:
    return ["more", "More work", [p(
        f"If you want the Firm to do anything outside {than}, we will discuss a new written agreement and fee first.")]]


def _other_side(who: str = "the other side") -> list:
    return ["contact", "Contact with " + who, [p(
        f"Once I notify {who} or its lawyer that I represent you, they should contact me, not you, about this matter. "
        "If they contact you, tell me.")]]


HONEST = b("tell me the truth about your situation.")
MOVED = b("tell me right away if your phone number, email or address changes, or if you receive new papers; and")
RETAINER = ("The retainer is an advance deposit against fees and costs. It remains your property until earned and will be "
            "held in the Firm's client trust (IOLTA) account.")
INVOICE = "Please raise any question about an invoice in writing within fifteen (15) days of receiving it."


def _hourly_ending(x: dict) -> list:
    return ["ending", "Ending the representation", [p(
        "You may end the representation at any time. If it ends, you agree to pay for the work done and costs incurred "
        "through that date, including reasonable time needed to transfer your file and, where necessary, to seek the "
        "court's permission to withdraw. The Firm will refund any unearned part of the retainer and give you your file.")]]


# ── The letters ──────────────────────────────────────────────────────────────

def flat_fee(x: dict) -> dict:
    x = {**x, "two_ways": not x["options"]}
    fee = [p("The fee is a flat fee for the work described in Section {s:scope}. It is not billed by the hour, and it will "
             "not go up or down based on how many hearings the case takes or how it ends. The Firm keeps its own records "
             "of time spent; you will not be billed from them.")]
    if x["options"]:
        if x["flat_full"] != BLANK:
            fee.append(p(f"The flat fee is {x['flat_full']}."))
        fee += [p("Please initial ONE payment option:"), *_options(x), p(LATE_PAYMENT)]
    else:
        fee += [p("Please initial ONE payment option:"),
                ("o", f"Option A, Paid in Full: A flat fee of {x['flat_full']}, paid in full before work begins."),
                ("o", f"Option B, Two Payments: A flat fee of {x['flat_split_total']}, paid in two installments: "
                      f"{x['flat_first']} before work begins, and {x['flat_second']} due on or before {x['second_due']}. "
                      "Option B costs more than Option A because the Firm carries part of the fee while your case is "
                      "underway."), p(LATE_PAYMENT)]
    fee += [p(t) for t in NONREFUNDABLE]
    fee += [p("The fee is not refundable simply because of the outcome of the case, including if charges are dismissed "
              "early."), _initial_fee(x)]
    included = (p(f"Also included in this fee: {x['included'].rstrip('.')}.") if x["included"] else
                p("Also included in this fee (check any that apply): ___\u00a0Bench trial in General Sessions  ___\u00a0Petition "
                  "for restricted driver's license  ___\u00a0Expungement petition if the case is dismissed  "
                  "___\u00a0Other:\u00a0____________________"))
    return {
        "re": f"Engagement for your defense: {x['charges']}, {x['court']}, {x['case_no']}",
        "sections": [
            ["scope", "What we will do", [
                p(f"The Firm will represent you on the charge(s) of {x['charges']} pending in the {x['court']}, "
                  f"{x['case_no']}. That includes:"),
                b("reviewing the warrant, citation and available discovery;"),
                b("investigating as reasonably necessary to evaluate your defenses;"),
                b("communicating and negotiating with the prosecution;"),
                b("appearing in court through disposition in the court named above, including any preliminary hearing, "
                  "motion hearings, and a plea or dismissal; and"),
                b("advising you about your options at each stage."), included, YOUR_LAWYER]],
            ["excluded", "What this does not cover", [
                p("Unless included above or agreed in a later signed writing, this agreement does not cover:"),
                b("a jury or bench trial;"),
                b("representation in Criminal or Circuit Court after the case is bound over to the grand jury or indicted;"),
                b("any appeal;"), b("probation violation proceedings;"),
                b("a petition for expungement or for a restricted driver's license;"),
                b("any separate administrative, civil, forfeiture or immigration proceeding; or"),
                b("any other charge or case."),
                *([p(x["excluded"].rstrip(".") + ".")] if x["excluded"] else [])]],
            RESULTS, PAPERS,
            ["fee", "The fee", fee],
            ["expenses", "Expenses", [
                p("The flat fee does not include costs, such as court costs, fines, and fees assessed by the court; filing "
                  "and service fees; subpoena fees; transcript and recording charges; investigator fees; independent "
                  "testing of blood or other evidence; and expert witness fees. You pay those directly or reimburse the "
                  "Firm at cost, and the Firm will not spend more than $100 on any one expense without your approval. "
                  "Court costs, fines and fees assessed when your case is decided are your responsibility.")]],
            _more_work(),
            ["duties", "Your responsibilities", [
                p("You agree to:"),
                b("appear at every court date unless I tell you in writing that you are excused, because missing one can "
                  "result in a warrant for your arrest and forfeiture of your bond;"),
                b("follow all conditions of your bond or release;"),
                b("not discuss the facts of the case with anyone other than me, including on social media;"),
                b("tell me if you are not a United States citizen, because a charge or plea can have serious immigration "
                  "consequences;"), MOVED, HONEST]],
            _conflicts(x),
            _withdrawal("you do not cooperate or do not make a required payment"),
            _communication(),
            ["ending", "Ending the representation", [p(
                "You may end the representation at any time. The fee is not refunded except as Section {s:fee} and the "
                "Rules of Professional Conduct provide. Either way, the Firm will give you your file. The representation "
                "ends when the case is resolved in the court named above or when the work in Section {s:scope} is "
                "complete, whichever comes first.")]],
            FILES, ENTIRE],
        "accept": "including the nonrefundable flat fee in Section {s:fee}",
    }


def limited(x: dict) -> dict:
    x = {**x, "two_ways": False}
    flat = x["flat_full"] != BLANK or bool(x["options"])
    hourly = x["hourly_rate"] != BLANK and not flat
    both = not flat and not hourly
    hourly_text = (f"You agree to pay for the Firm's work at my hourly rate of {x['hourly_rate']}, recorded in tenths of an "
                   f"hour, and to pay a retainer of {x['retainer']} before work begins. {RETAINER} Any unearned balance "
                   "will be refunded when the representation ends, and you agree to replenish the retainer within seven "
                   f"(7) days of a request. {INVOICE}")
    if both:
        fee = [p("Please initial ONE:"), ("o", "Hourly: " + hourly_text),
               ("o", f"Flat fee: You agree to pay a flat fee of {x['flat_full']}, paid before work begins, on the terms below."),
               *[p(t) for t in NONREFUNDABLE]]
    elif hourly:
        fee = [p(hourly_text)]
    else:
        amount = "" if x["options"] and x["flat_full"] == BLANK else f"{x['flat_full']}, "
        fee = [p(f"The fee is {amount}a flat fee for the work described in Section {{s:scope}}"
                 + (". " if x["options"] else ", paid before work begins. ") +
                 "It is not billed by the hour, and it will not go up or down based on how many hearings the case takes or "
                 "how it ends.")]
        if x["options"]:
            fee += [p("Please initial ONE payment option:"), *_options(x), p(LATE_PAYMENT)]
        fee += [*[p(t) for t in NONREFUNDABLE], _initial_fee(x)]
    tasks = _bullets(x["scope"])
    return {
        "re": f"Limited-scope engagement: {x['re_matter']}",
        "sections": [
            ["scope", "What we will do", [
                p(f"The Firm will represent you in connection with {x['matter']}. The Firm's work is limited to:"),
                *tasks, YOUR_LAWYER]],
            ["excluded", "What this does not cover", [
                p((x["excluded"].rstrip(".") + ". " if x["excluded"] else
                   "This agreement does not cover any appeal, a proceeding in any other court, or any other claim, case or "
                   "dispute. ") + "It does not cover any work not listed in Section {s:scope}, even if it arises from the "
                  "same matter.")]],
            RESULTS, PAPERS,
            ["fee", "The fee", fee],
            ["limit", "Limited scope", [
                p("You and the Firm agree, as Rule 1.2(c) of the Tennessee Rules of Professional Conduct permits, that the "
                  "Firm's representation is limited to the work in Section {s:scope}. The Firm is not your lawyer for "
                  "anything else, including the matters in Section {s:excluded}, and will not be responsible for "
                  "deadlines or issues outside that scope. I have explained what a limited-scope representation means, "
                  "what it leaves to you, and that you may hire a lawyer for full representation instead. If the court "
                  "requires it, the Firm will file a notice that its appearance is limited."),
                ("i", "I understand and agree to this limited scope.")]],
            ["expenses", "Expenses", [
                p("The fee does not include court filing fees, service and subpoena fees, postage or the cost of records. "
                  "You pay those directly or reimburse the Firm at cost, and the Firm will not spend more than $100 on any "
                  "one expense without your approval. Any amount you agree to pay another party is paid by you "
                  "directly.")]],
            _more_work(),
            ["duties", "Your responsibilities", [
                p("You agree to:"), b("give me copies of every paper you received about this matter;"),
                b("answer my questions and give me the information I ask for promptly;"), MOVED, HONEST]],
            _other_side(), _conflicts(x),
            _withdrawal("you do not cooperate or do not make a required payment"),
            _communication(),
            ["ending", "Ending the representation", [p(
                "You may end the representation at any time. " +
                ("The fee is not refunded except as Section {s:fee} and the Rules of Professional Conduct provide. "
                 if not hourly else "You agree to pay for the work done through that date, and any unearned part of the "
                                    "retainer will be refunded. ") +
                "Either way, the Firm will give you your file. The representation ends when the work in Section {s:scope} "
                "is complete. The Firm will then tell you in writing that its work is done.")]],
            FILES, ENTIRE],
        "accept": ("including " + ("the nonrefundable flat fee in Section {s:fee} and " if flat else
                                   "the fee in Section {s:fee} and ") + "the limited scope in Section {s:limit}"),
    }


def hourly(x: dict) -> dict:
    return {
        "re": f"Engagement: {x['re_matter']}",
        "sections": [
            ["scope", "What we will do", [
                p(f"The Firm will represent you regarding {x['matter']}."), YOUR_LAWYER]],
            ["excluded", "What this does not cover", [
                p((x["excluded"].rstrip(".") + ". " if x["excluded"] else "") +
                  "This agreement does not cover any appeal or any other matter unless we agree in writing.")]],
            RESULTS, PAPERS,
            ["fee", "The fee", [
                p(f"You agree to pay for the time spent on your matter at my hourly rate of {x['hourly_rate']}. Time is "
                  "recorded in tenths of an hour. You will be billed for all time reasonably spent on your matter, "
                  "including legal research, drafting, document review, case preparation, court appearances, conferences, "
                  "written and oral communications, travel time, and time spent waiting for court. If I ever ask another "
                  "lawyer or staff member to work on your matter, I will tell you their rate in writing first."),
                p("Legal matters, particularly contested ones, can be time-intensive and expensive. Total fees and costs "
                  "may exceed the retainer depending on the issues, the conduct of other parties, discovery, motions, "
                  "hearings and trial.")]],
            ["retainer", "Retainer", [
                p(f"You agree to pay an initial retainer of {x['retainer']} before work begins. {RETAINER} Fees and costs "
                  "will be paid from it as they are billed, and any unearned balance will be refunded when the "
                  "representation ends. If it is used up first, you agree to replenish it within seven (7) days of my "
                  "request, or sooner if a deadline, hearing or mediation requires. The Firm may require an additional "
                  "deposit before substantial work such as contested hearings, mediation, extensive discovery, expert "
                  "work or trial preparation.")]],
            ["expenses", "Expenses", [
                p("You also agree to pay reasonable costs, including filing fees, service and subpoena fees, court reporter "
                  "and transcript charges, postage and delivery, and travel. I will consult with you before any "
                  "significant expense when reasonably practicable.")]],
            ["invoices", "Invoices", [
                p("You will receive an invoice showing the work performed, the time spent, and how the retainer was "
                  f"applied. Invoices are due on receipt. {INVOICE} The Firm may suspend work, to the extent the Rules of "
                  "Professional Conduct and court rules permit, if invoices remain unpaid or the retainer is not "
                  "replenished.")]],
            ["duties", "Your responsibilities", [
                p("You agree to:"), b("give me copies of every paper and record about this matter, and keep the ones you have;"),
                b("answer my questions and give me the information I ask for promptly;"), MOVED, HONEST]],
            _other_side(), _conflicts(x),
            _withdrawal("you do not cooperate, do not pay an invoice, or do not replenish the retainer"),
            _communication(), _hourly_ending(x), FILES, ENTIRE],
        "accept": "including the hourly fee in Section {s:fee} and the retainer in Section {s:retainer}",
    }


def evergreen(x: dict) -> dict:
    return {
        "re": f"Advisory engagement: {x['re_matter']}",
        "sections": [
            ["scope", "What we will do", [
                p(f"The Firm will give you ongoing legal advice and guidance regarding {x['matter']}, including:"),
                *_bullets(x["scope"]), YOUR_LAWYER]],
            ["excluded", "What this does not cover", [
                p((x["excluded"].rstrip(".") + ". " if x["excluded"] else "") +
                  "This agreement covers advice and consultation only. Litigation, court filings, hearings, contested "
                  "proceedings and other substantial legal work need a new or amended written agreement and may need an "
                  "additional retainer.")]],
            RESULTS, PAPERS,
            ["fee", "The fee", [
                p(f"You agree to pay for the time spent on your matter at my hourly rate of {x['hourly_rate']}, recorded in "
                  "tenths of an hour. This includes legal research, document review, drafting, conferences, strategy "
                  "discussions, factual investigation, and written or oral communications.")]],
            ["retainer", "Evergreen retainer", [
                p(f"You agree to pay an evergreen retainer of {x['retainer']} before work begins. {RETAINER} Fees and costs "
                  "will be paid from it as they are billed, and you agree to replenish it to its full amount within seven "
                  "(7) days of each request, or sooner if an emergency, deadline or hearing requires. Any unearned balance "
                  f"will be refunded when the representation ends. {INVOICE}")]],
            ["expenses", "Expenses", [
                p("You also agree to pay reasonable costs, such as filing fees, postage, records charges and travel. I will "
                  "consult with you before any significant expense.")]],
            ["duties", "Your responsibilities", [
                p("You agree to:"), b("give me the documents and information I need to advise you;"),
                b("tell me before you act on something we have discussed if the facts have changed;"), MOVED, HONEST]],
            _conflicts(x),
            _withdrawal("you do not cooperate or do not replenish the retainer"),
            _communication(), _hourly_ending(x), FILES, ENTIRE],
        "accept": "including the hourly fee in Section {s:fee} and the evergreen retainer in Section {s:retainer}",
    }


def contingency(x: dict) -> dict:
    appeal = []
    stages = [b(f"{x['pct_pre_suit']} of the gross recovery if the matter is resolved before a lawsuit is filed;"
                + ("" if x["has_appeal_pct"] else " and")),
              b(f"{x['pct_suit']} of the gross recovery if the matter is resolved after a lawsuit is filed"
                + ("; and" if x["has_appeal_pct"] else "."))]
    if x["has_appeal_pct"]:
        stages.append(b(f"{x['pct_appeal']} of the gross recovery if the matter is resolved after a notice of appeal is "
                        "filed by either side."))
    else:
        appeal = [p("An appeal by either side is not covered by this agreement; if one is filed, we will discuss and put in "
                    "writing whether and on what terms the Firm will handle it.")]
    return {
        "re": f"Contingency fee engagement: {x['re_matter']}",
        "sections": [
            ["scope", "What we will do", [
                p("The Firm will represent you in your claims for personal injuries and related damages arising from "
                  f"{x['matter']}. That includes:"),
                b("investigating the claim and gathering medical records and bills;"),
                b("presenting the claim to the responsible parties and their insurers, and to your own insurer for any "
                  "uninsured or underinsured motorist coverage;"),
                b("negotiating a settlement; and"),
                b("if needed and with your agreement, filing suit and handling the case through trial in the trial court."),
                YOUR_LAWYER]],
            ["excluded", "What this does not cover", [
                p("Unless we agree otherwise in writing, this agreement does not cover:"),
                b("any appeal, except as stated in Section {s:fee};"), b("your property damage claim;"),
                b("workers' compensation, Social Security or other benefit claims;"),
                b("defending any claim made against you;"), b("bankruptcy, probate or tax matters; or"),
                b("any other matter."),
                *([p(x["excluded"].rstrip(".") + ".")] if x["excluded"] else [])]],
            RESULTS,
            ["deadlines", "Deadlines", [
                p("Personal injury claims in Tennessee generally must be filed within one year (T.C.A. § 28-3-104), and "
                  "some claims have shorter notice requirements. The Firm will track the deadline that applies to your "
                  "claim. If the representation ends for any reason, the deadline keeps running, and you should consult "
                  "another lawyer promptly.")]],
            ["fee", "The contingency fee", [
                p("You owe the Firm a fee only if there is a recovery. The fee is a percentage of the gross recovery, "
                  "set by the stage at which the matter is resolved:"), *stages, *appeal,
                p("\"Gross recovery\" means the total amount or value received on your claims, whether by settlement, "
                  "judgment or arbitration award, including payments under your own uninsured or underinsured motorist "
                  "coverage, before expenses, liens or medical bills are paid. If no recovery is made, you owe no fee."),
                p("If this claim is a health care liability action, the fee will not exceed one-third (33⅓%) of the "
                  "recovery, as required by T.C.A. § 29-26-120, whatever the percentages above say."),
                ("i", "I understand how the contingency fee is calculated.")]],
            ["expenses", "Case expenses", [
                p("Case expenses are the costs of pursuing your claim, such as filing and service fees, medical records and "
                  "bill charges, deposition and court reporter fees, expert witness fees, accident reconstruction, "
                  "mediation fees and travel. The Firm will advance them as needed. Advanced expenses will be repaid to "
                  "the Firm from your share of any recovery, after the contingency fee has been calculated on the gross "
                  "recovery. If there is no recovery, you will not owe the Firm for expenses it advanced. I will consult "
                  "with you before any single expense over $1,000.")]],
            ["liens", "Medical bills, liens and reimbursement claims", [
                p("Hospitals, health insurers, Medicare, Medicaid (TennCare) and others may claim repayment from your "
                  "recovery for bills they paid. Valid liens and reimbursement claims, and medical bills that remain "
                  "unpaid, will be paid from your share of the recovery. The Firm will work to identify these claims and "
                  "to negotiate them down where possible, but you remain responsible for them whether or not they are "
                  "reduced.")]],
            ["settlement", "Settlement is your decision", [
                p("The Firm will not settle your claim without your consent. I will tell you about every settlement offer "
                  "and give you my advice, but the decision to accept or reject an offer is yours.")]],
            ["closing", "Closing statement", [
                p("When the matter ends with a recovery, you will receive a written closing statement showing the outcome, "
                  "the gross recovery, the fee and how it was calculated, each expense, each lien or bill paid, and the "
                  "amount paid to you. Settlement funds will be deposited into the Firm's client trust (IOLTA) account and "
                  "paid out only as the closing statement shows, after you sign it.")]],
            ["duties", "Your responsibilities", [
                p("You agree to:"), b("keep your medical appointments and follow your providers' advice;"),
                b("refer all insurance adjusters and other parties to me and not give recorded statements;"),
                b("not post about the accident, your injuries or your activities on social media;"), MOVED, HONEST]],
            _conflicts(x), _withdrawal("you do not cooperate"), _communication(),
            ["ending", "Ending the representation", [p(
                "You may end the representation at any time. If it ends before a recovery, the Firm may be entitled to a "
                "fee for the reasonable value of its work, payable only from any later recovery on your claims and not "
                "more than the contingency fee in Section {s:fee}, together with repayment of expenses it advanced. "
                "Either way, the Firm will give you your file.")]],
            FILES, ENTIRE],
        "accept": "including the contingency fee in Section {s:fee} and the case expenses in Section {s:expenses}. Rule "
                  "1.5(c) of the Tennessee Rules of Professional Conduct requires these terms to be in a writing I sign",
    }


def non_engagement(x: dict) -> dict:
    return {
        "re": f"Non-Engagement: {x['re_matter']}", "numbered": False,
        "intro": f"Thank you for contacting MT Legal (\"the Firm\") about {x['matter']}. I appreciate the opportunity to "
                 "consider your matter. After review, the Firm has decided not to represent you in this matter. This "
                 "letter confirms that decision so that there is no misunderstanding.",
        "sections": [
            ["none", "No attorney-client relationship", [p(
                "The Firm does not represent you, has not agreed to represent you, and will not take any action on your "
                "behalf in this matter, including filing anything, contacting any other party, or monitoring any deadline. "
                "No attorney-client relationship has been formed. Our decision is not a judgment about the merits of your "
                "matter, and you should not rely on anything said during our communications as legal advice about it.")]],
            ["deadlines", "Deadlines may apply", [p(
                "Your matter may be subject to strict deadlines, including statutes of limitations, court dates, and other "
                "time limits, which may already be running. If those deadlines pass, you may lose rights or claims "
                "permanently. If you wish to pursue this matter, I strongly encourage you to consult another attorney "
                "right away. If you need help finding one, the Nashville Bar Association lawyer referral service and the "
                "Tennessee Bar Association can assist you.")]],
            ["files", "Your information and documents", [p(
                "Information you shared with the Firm about your matter will be kept confidential as required by the "
                "Tennessee Rules of Professional Conduct. If you provided any original documents, they are enclosed or "
                "available for you to pick up. The Firm has not kept copies except as needed to record this decision and "
                "check for conflicts of interest.")]],
            ["fee", "No fee", [p(
                "No fee is owed to the Firm for our review of your matter. Thank you again for considering MT Legal, and I "
                "wish you the best in resolving this matter.")]]],
        "accept": "",
    }


BUILDERS = {"flat_fee": flat_fee, "hourly": hourly, "evergreen": evergreen, "contingency": contingency,
            "limited": limited, "non_engagement": non_engagement}


# ── Putting a letter together ────────────────────────────────────────────────

# Other names for a section, so "add to the costs section" finds it.
_SAME = {n: k for k, names in {
    "the fee": ("fee", "fees", "flat fee", "payment", "the contingency fee", "contingency fee", "fees and payment"),
    "expenses": ("costs", "costs and expenses", "case expenses"),
    "what we will do": ("scope", "scope of representation", "scope of work", "scope of services"),
    "what this does not cover": ("exclusions", "not included", "what is not covered"),
    "commercial ai tools": ("ai", "ai use", "ai usage", "your use of commercial ai tools"),
    "ending the representation": ("termination", "ending", "ending our relationship"),
    "your responsibilities": ("your obligations", "client responsibilities"),
    "retainer": ("evergreen retainer",),
    "files": ("file retention",), "results": ("no guarantee",),
}.items() for n in names}


def same_title(a: str, b_: str) -> bool:
    def key(t):
        t = re.sub(r"[^a-z0-9]+", " ", t.lower()).strip()
        return _SAME.get(t, t)
    return key(a) == key(b_)


def _plain(v):
    if isinstance(v, list):
        return [_plain(i) for i in v]
    return re.sub(r"\*{2,}", "", re.sub(r"[{}]", "", v)) if isinstance(v, str) else v


def build(kind: str, x: dict, ai_use: bool = False, changes=()) -> dict:
    """The letter: {re, intro, sections: [(number or None, title, blocks)], accept}."""
    # The file's own words can't carry the marks this module uses.
    letter = BUILDERS[kind]({k: _plain(v) for k, v in x.items()})
    sections = [[key, title, list(blocks)] for key, title, blocks in letter["sections"]]

    def insert(new):
        at = next((i for i, s in enumerate(sections) if s[0] == "withdrawal"), len(sections))
        sections.insert(at, new)
    if ai_use:
        insert(["ai", AI_TITLE, [p(t) for t in AI_USE]])
    for n, c in enumerate(changes):
        blocks = [b(re.sub(r"^[-•*]\s+", "", l)) if re.match(r"[-•*]\s", l) else p(l)
                  for l in _plain(c["text"]).split("\n")]
        hit = next((s for s in sections if same_title(s[1], c["heading"])), None)
        if hit is None:
            insert([f"own{n}", c["heading"], blocks])
        elif c["mode"] == "replace":
            hit[2] = blocks
        else:
            hit[2] += blocks
    numbers = {s[0]: i for i, s in enumerate(sections, 1)}

    def refs(text):
        return re.sub(r"\{s:(\w+)\}", lambda m: str(numbers.get(m[1], m[1])), text)
    numbered = letter.get("numbered", True)
    return {"re": letter["re"], "intro": letter.get("intro", INTRO), "accept": refs(letter["accept"]),
            "sections": [(i if numbered else None, title, [(k, refs(t)) for k, t in blocks])
                         for i, (_, title, blocks) in enumerate(sections, 1)]}
