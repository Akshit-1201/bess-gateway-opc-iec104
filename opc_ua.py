import asyncio
import logging
import random
from asyncua import Server, ua

# Configure logging for cleaner output
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s | %(levelname)-8s | %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)

# Suppress verbose asyncua logs
logging.getLogger('asyncua').setLevel(logging.WARNING)
logging.getLogger('asyncua.server').setLevel(logging.WARNING)

_logger = logging.getLogger(__name__)

# SoC parameters
SOC_INITIAL = 0.85
SOC_MAX = 1.0
SOC_MIN = 0.4
SOC_STEP_PER_SEC = 0.1  # change per second when charging/discharging
SOC_UPDATE_INTERVAL = 1.0  # seconds


async def active_power_updater(power_var):
    """Existing loop that simulates active power every 5 seconds."""
    while True:
        await asyncio.sleep(5)
        new_power = 0.12 + random.uniform(-1, 0.88)
        try:
            await power_var.write_value(new_power)
            _logger.info(f"ActivePower updated: {new_power:.2f} kW")
        except Exception as e:
            _logger.warning(f"Failed to write ActivePower: {e}")

async def soc_charger_loop(soc_var, status_var):
    """
    Loop that updates SoC once per second depending on ChargeDischargeStatus:
      - 1.0 -> charge (increase SoC by SOC_STEP_PER_SEC, cap SOC_MAX)
      - -1.0 -> discharge (decrease SoC by SOC_STEP_PER_SEC, floor SOC_MIN)
      - 0.0 -> idle (no change)
    """
    while True:
        try:
            # Read current status and SoC
            status = await status_var.get_value()
            current_soc = float(await soc_var.get_value())

            # Determine change
            if status is None:
                status = 0.0

            # Normalize numeric values that might be booleans or other types
            try:
                status_val = float(status)
            except Exception:
                status_val = 0.0

            new_soc = current_soc
            if status_val == 1.0:
                new_soc = current_soc + SOC_STEP_PER_SEC
                if new_soc > SOC_MAX:
                    new_soc = SOC_MAX
                if new_soc != current_soc:
                    await soc_var.write_value(new_soc)
                    _logger.info(f"SoC CHARGE -> {current_soc:.2f} -> {new_soc:.2f}")
            elif status_val == -1.0:
                new_soc = current_soc - SOC_STEP_PER_SEC
                if new_soc < SOC_MIN:
                    new_soc = SOC_MIN
                if new_soc != current_soc:
                    await soc_var.write_value(new_soc)
                    _logger.info(f"SoC DISCHG -> {current_soc:.2f} -> {new_soc:.2f}")
            else:
                # idle — still log (optional)
                _logger.debug(f"SoC idle: {current_soc:.2f} (status={status_val})")

        except Exception as e:
            _logger.warning(f"Error in SoC charger loop: {e}")

        await asyncio.sleep(SOC_UPDATE_INTERVAL)

async def main():
    """
    This script creates and runs an OPC UA server simulating a BESS.
    """
    # --- 1. Server Setup ---
    server = Server()
    await server.init()
    server.set_endpoint("opc.tcp://0.0.0.0:4840/bess/server/")
    server.set_server_name("BESS Simulation Server")

    # --- 2. Namespace and Address Space Setup ---
    uri = "http://examples.bess.com"
    idx = await server.register_namespace(uri)

    objects = server.get_objects_node()
    bess_obj = await objects.add_object(idx, "BESS")

    # --- 3. Add BESS Variables (Tags) ---
    soc_var = await bess_obj.add_variable(idx, "SoC", SOC_INITIAL)
    power_var = await bess_obj.add_variable(idx, "ActivePower", 0.12)
    
    setpoint_var = await bess_obj.add_variable(idx, "DispatchSetpoint", 0.0)
    await setpoint_var.set_writable()
    
    charge_status_var = await bess_obj.add_variable(idx, "ChargeDischargeStatus", 0.0)
    await charge_status_var.set_writable()

    _logger.info("Starting BESS OPC UA Server...")
    _logger.info(f"Endpoint: opc.tcp://0.0.0.0:4840/bess/server/")
    _logger.info(f"ActivePower NodeId: {power_var.nodeid}")
    _logger.info(f"DispatchSetpoint NodeId: {setpoint_var.nodeid}")
    _logger.info(f"ChargeDischargeStatus NodeId: {charge_status_var.nodeid}")
    
    async with server:
        _logger.info("Server is running and ready for connections")
        
        # Start background tasks:
        tasks = [
            asyncio.create_task(active_power_updater(power_var)),
            asyncio.create_task(soc_charger_loop(soc_var, charge_status_var)),
        ]

        # Wait until tasks finish (they won't unless cancelled)
        try:
            await asyncio.gather(*tasks)
        except asyncio.CancelledError:
            _logger.info("Background tasks cancelled, server shutting down")

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        _logger.info("Server shutdown requested")