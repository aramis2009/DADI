# Real job: dispatch-guide data-entry operator

**Company**: road freight carrier (Santiago branch).
**System**: internal portal "SGT" on ASP.NET WebForms (IIS 8.5, .NET 4.0), no API. Everything is a `POST` to the same `.aspx` with `__VIEWSTATE`, `__EVENTTARGET` and `__EVENTVALIDATION`; some dropdowns use an UpdatePanel (`X-MicrosoftAjax: Delta=true`) and a couple of `.asmx`/`.ashx` services return JSON. The portal UI is in Spanish.

**What the person does in a workday** (what the team knows beforehand, without looking at the network):
1. Logs in.
2. Gets a Transport Order (OT) by email and searches it by number.
3. Opens the OT detail (origin, destination, packages, weight, customer RUT).
4. Creates a dispatch guide from the OT: searches the customer by RUT, picks the destination region and comuna, checks the rate.
5. Adds the cargo items (description, packages, weight), fixes one and deletes another entered by mistake.
6. Attaches the scanned purchase order (PDF).
7. Saves the guide (the system assigns a folio) and prints it as PDF.
8. When the truck picks up the load, changes the guide status to "En tránsito" (in transit).
9. Voids a guide from the day before that had the wrong recipient RUT (with a reason).
10. Exports the day's guides to Excel for the supervisor.
11. Logs out.

**Business actions** (list for `--actions` / Jev `choice` questions):
log in, search transport order, view transport order detail, search customer by RUT, check rate, add item to guide, edit guide item, delete guide item, attach document, create dispatch guide, print guide, change guide status, search guide, view guide detail, void guide, export guides report, log out
