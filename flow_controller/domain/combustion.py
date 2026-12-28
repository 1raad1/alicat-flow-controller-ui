"""Combustion arithmetic on measured flows, independent of the interface.

Everything here answers the same question from a different angle: given the
volumetric flows the meters are reporting right now, what is the burner
actually doing?  Three numbers come out of it --

* **phi**, the equivalence ratio, from the oxygen the fuel demands against the
  oxygen the air carries;
* **thermal power**, from the lower heating value of each fuel;
* **bulk velocity** at the inlet, which needs a diameter the software cannot
  know and the operator has to declare.

All flows are volumetric and referenced to Alicat's default standard
conditions. A ratio of two flows is therefore a ratio of mole counts and no
density enters into it. Density is used where mass or mass-based heating value
is required, using the matching Alicat Gas Select reference values.

Nothing here reads a widget or a controller.  The session hands it numbers and
gets numbers back, which is what lets a test check the physics without a rig.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .gas_properties import (
    AIR_O2_FRACTION,
    DENSITY_KG_PER_M3,
    LHV_MJ_PER_KG,
)

#: The fuels the rig burns, in the order they are displayed.
FUELS = ('CH4', 'H2', 'NH3')

#: Moles of O2 demanded per mole of fuel:
#:   CH4 + 2 O2    -> CO2 + 2 H2O    (2.00 mol O2 / mol CH4)
#:   2 H2 + O2     -> 2 H2O          (0.50 mol O2 / mol H2)
#:   4 NH3 + 3 O2  -> 2 N2 + 6 H2O   (0.75 mol O2 / mol NH3)
#: Oxygen balance for the combined CH4/H2/NH3 + air reaction
#: Oxygen balance: O2_air * a = 2*CH4 + 0.5*H2 + 0.75*NH3
O2_PER_FUEL = {'CH4': 2.00, 'H2': 0.50, 'NH3': 0.75}

#: Mole fraction of O2 in dry air.
O2_IN_AIR = AIR_O2_FRACTION

#: Thermal power per SLPM of each fuel, kW.  Precomputed because it is the
#: inner term of a calculation that runs on every acquisition pass:
#:   (MJ/kg * kg/m^3) / 60 = kW per L/min.
KW_PER_SLPM = {fuel: LHV_MJ_PER_KG[fuel] * DENSITY_KG_PER_M3[fuel] / 60.0
               for fuel in FUELS}

#: Explicit Gas Select densities at Alicat's default standard conditions.
DENSITY = DENSITY_KG_PER_M3

_INFINITIES = (float('inf'), float('-inf'))


def _clean(value):
    """A flow as a finite non-negative float.  Anything else reads as zero.

    Samples arrive as whatever the telemetry parsed, which is ``None`` for a
    controller that did not answer.  A line that said nothing contributes
    nothing to a sum; it does not stop a display refresh halfway through with
    a ``TypeError``.
    """
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if number != number or number in _INFINITIES:
        return 0.0
    return number if number > 0.0 else 0.0


def normalise(fuels):
    """``{fuel: SLPM}`` covering every known fuel, cleaned.

    Callers pass whichever fuels they happen to have -- a pilot-only stage has
    one, the standard rig has three -- and get back all of them, so the code
    downstream can index without asking whether a key is there.
    """
    fuels = fuels or {}
    return {fuel: _clean(fuels.get(fuel)) for fuel in FUELS}


def power_kw(fuels):
    """Thermal power of the fuel flowing, kW, on lower heating values.

    This is heat *released* by complete combustion, not shaft or electrical
    output: it is the firing rate the rig is running at, and it is the same
    quantity the auto-calculation takes as its input, so a stored target of
    10 kW should read back as about 10 kW once the flows have settled.
    """
    return sum(KW_PER_SLPM[fuel] * flow
               for fuel, flow in normalise(fuels).items())


def bulk_velocity(total_slpm, diameter_mm):
    """Bulk velocity through a round inlet, m/s, or ``None`` without a bore.

    Volumetric flow over cross-sectional area, both at standard conditions:
    this is the cold-flow velocity the mixture enters at, not a velocity in the
    flame, and it knows nothing about preheat.  ``None`` when no diameter has
    been declared, because a velocity computed against a guessed bore is a
    number that looks like a measurement and is not one.
    """
    try:
        diameter = float(diameter_mm)
    except (TypeError, ValueError):
        return None
    if not diameter > 0.0:
        return None
    area = math.pi * (diameter / 1000.0) ** 2 / 4.0        # m^2
    return _clean(total_slpm) / 60000.0 / area             # (m^3/s) / m^2


@dataclass(frozen=True)
class CombustionEstimate:
    """What one set of measured flows says the burner is doing.

    A value object rather than a tuple: this crosses from the session to the
    view whole, and a view that unpacked positional numbers would be one
    inserted field away from labelling every tile wrongly.
    """

    phi: float
    power_kw: float
    velocity: float | None                 # m/s at the declared inlet


def estimate(fuels, air, diameter_mm=None, inert=0.0):
    """Every derived number for one set of flows, in one pass over them.

    Grouped into a single call because the tiles are read together and must
    therefore agree with each other: computing phi from this pass and the power
    from the next would put two moments of the rig side by side on one card.
    """
    fuels = normalise(fuels)
    air = _clean(air)
    inert = _clean(inert)
    ch4 = fuels['CH4']
    h2 = fuels['H2']
    nh3 = fuels['NH3']
    fuel_total = ch4 + h2 + nh3
    need = (O2_PER_FUEL['CH4'] * ch4 + O2_PER_FUEL['H2'] * h2 + O2_PER_FUEL['NH3'] * nh3) / O2_IN_AIR
    power = KW_PER_SLPM['CH4'] * ch4 + KW_PER_SLPM['H2'] * h2 + KW_PER_SLPM['NH3'] * nh3
    return CombustionEstimate(
        phi=(need / air if air > 0.0 and need > 0.0 else 0.0),
        power_kw=power,
        velocity=bulk_velocity(fuel_total + air + inert, diameter_mm),
    )


class CombustionCalculator:
    """The rig's combustion arithmetic, as one object a session can hold.

    The RQL auto-calculation takes a calculator to work through, which is how a
    test substitutes one.  The CSV writer calls :meth:`phi`.
    """

    def stoich_air(self, nh3_flow, h2_flow, ch4_flow=0.0):
        oxygen = (O2_PER_FUEL['CH4'] * _clean(ch4_flow)
                  + O2_PER_FUEL['H2'] * _clean(h2_flow)
                  + O2_PER_FUEL['NH3'] * _clean(nh3_flow))
        return oxygen / O2_IN_AIR

    def phi(self, nh3_flow, h2_flow, air_flow, ch4_flow=0.0):
        """Equivalence ratio: the stoichiometric air need over the air supplied.

        Zero means *no answer* rather than a very lean flame: there is either
        no fuel to burn or no air to burn it in.
        """
        air = _clean(air_flow)
        if air <= 0.0:
            return 0.0
        need = self.stoich_air(nh3_flow, h2_flow, ch4_flow)
        return need / air if need > 0.0 else 0.0

    def power_kw(self, fuels):
        return power_kw(fuels)
