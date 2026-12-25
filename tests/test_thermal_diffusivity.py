"""Температуропроводность для тепловой задачи берётся из выбранного материала."""
from types import SimpleNamespace as NS

from app.services.simulation_service import SimulationService


def _service():
    return SimulationService.__new__(SimulationService)


def _sim(material):
    members = [NS(material=material)] if material is not None else []
    return NS(materials=members)


STEEL = NS(name='Сталь', thermal_conductivity=45.4, density=7850.0, heat_capacity=461.0)
ALLOY = NS(name='BKHA-1B', thermal_conductivity=125.89, density=7390.56, heat_capacity=556.49)
PROPS = NS(a_steel=12.54, a_air=21.02, ksteel=90.5, rhosteel=8200.0, cpsteel=500.0)


def test_steel_matches_reference():
    a_steel, a_air = _service()._thermal_diffusivities(_sim(STEEL), PROPS)
    assert abs(a_steel - 12.54) < 0.02      # эталон L_ThermElast: 12.54 мм2/с
    assert abs(a_air - 21.02) < 1e-9


def test_alloy_changes_result():
    a_steel, _ = _service()._thermal_diffusivities(_sim(ALLOY), PROPS)
    assert abs(a_steel - 30.61) < 0.05


def test_no_material_uses_initial_conditions():
    a_steel, _ = _service()._thermal_diffusivities(_sim(None), PROPS)
    assert a_steel == 12.54
    a_steel, _ = _service()._thermal_diffusivities(_sim(None), None)
    assert a_steel == SimulationService.DEFAULT_A_STEEL
