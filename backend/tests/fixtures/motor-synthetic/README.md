# Synthetic MOTOR-shaped responses

Everything in this folder is **synthetic**, written for CARVIS on 2026-12-18 by hand. No MOTOR response, sandbox
call, key or document was used or consulted: MOTOR was never contacted. The files only follow the field names of
MOTOR's public schema as summarized in the desk evaluation (`checkpoints/m3-motor-2026-12-18/desk-evaluation.md`,
outside the repository). The envelope (`Body`), the `BaseVehicle` names, `Taxonomy.Name` and the shape of
`AttributeMappings` are this adapter's assumptions, to be confirmed only by the owner-authorized in-memory smoke run.

- The vehicle is the reserved fictional make `simmotors` (`SimMotors`, `Sim One`). Every ID (900001 and up), value,
  note and fluid name is invented and describes no real car.
- `specifications.synthetic.json` holds records that `brain.motor.to_draft` maps and one record for each refusal.
- `fluids.synthetic.json` holds a fluid record whose grade, viscosity and capacity are refused.

Never load these files into a production scope or present them as a specification.
