# Real job: admissions clerk at a medical center

**Systems**: medical scheduling in Java JSF/PrimeFaces (everything is an AJAX POST to the same `.xhtml` with `javax.faces.ViewState`), a cashier module in classic PHP (`boleta.php?accion=...`, csrf token in a hidden input) and a REST JSON service to validate health insurance (FONASA/ISAPRE). No public API. Fictitious data; the portal UI is in Spanish.

**What the person does in a workday**:
1. Logs in.
2. A patient arrives: searches her by RUT, opens her record and updates phone and email.
3. Validates her health insurance (FONASA/ISAPRE).
4. Books her an appointment: picks specialty and professional, searches available slots and books.
5. Takes a phone call: reschedules another patient's appointment and cancels another one.
6. Charges the copay at the cashier: issues the receipt (boleta) and prints it.
7. Registers a new patient who had no record (validating their health insurance).
8. Exports the day's schedule for the head of admissions.
9. Logs out.

**Business actions**:
log in, search patient, view patient record, update patient data, validate health insurance, search available slots, book appointment, view patient bookings, reschedule appointment, cancel appointment, issue receipt, print receipt, register new patient, export day schedule, log out
