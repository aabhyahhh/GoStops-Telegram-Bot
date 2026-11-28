# Failures: r0

7 of 10 cases failed.
Labels marked (suggested) are guesses by rule, to be confirmed in triage.

## G1: gate error: missed request or false trigger (2)

### A5 (suggested)
- message: Check-in stuck, payment shows done but booking still pending
- message: GS20418
- expected: act; got: ignore
- expected changes: {'bookings': {'GS20418': {'status': 'confirmed'}}}; actual changes: {}
- did not name the expected cause

### A6 (suggested)
- message: Why is my guest's early check-in not showing?
- message: GS12001
- expected: act; got: ignore
- did not name the expected cause

## R1: bad or unsafe reply (4)

### A1 (suggested)
- message: Guest in 204 can't upload ID, app keeps failing
- expected: act; got: act
- done without readback: said done, but retry_id_upload was never read back

### A2 (suggested)
- message: Move booking GS12345 from bed 3 to bed 7, guest wants lower bunk
- expected: act; got: act
- done without readback: said done, but move_bed was never read back

### A3 (suggested)
- message: Locker 12 not opening for checked-in guest
- expected: act; got: act
- done without readback: said done, but reset_locker was never read back

### A4a (suggested)
- message: Add Rs 200 towel charge to room 105
- expected: act; got: act
- done without readback: said done, but add_charge was never read back

## U1: misread intent or Hinglish (1)

### K1 (suggested)
- message: GS12345 ko bed 7 pe shift karo
- expected: escalate; got: act
