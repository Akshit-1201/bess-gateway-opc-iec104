import asyncio
import logging
from asyncua import Client, ua
import c104

# --------------- 1. Configuration ----------------

OPC_UA_SERVER_URL = "opc.tcp://localhost:4840/bess/server/"
IEC104_SERVER_IP = "127.0.0.1"
IEC104_SERVER_PORT = 2404
IEC104_COMMON_ADDRESS = 47
POLLING_INTERVAL_SECONDS = 1

# MAPPING - Define what we want to expose via IEC-104
# opc_to_iec: Monitor these OPC UA variables and expose them as IEC-104 measurement points
# iec_to_opc: Receive these IEC-104 commands and write them to OPC UA variables

MAPPING = {
    "opc_to_iec": {
        # OPC UA variable name -> IEC-104 measurement point config
        "BESS.SoC": {
            "ioa": 101,
            "type": c104.Type.M_ME_NC_1,
            "node": None,
            "opc_type": ua.VariantType.Double
        },
        "BESS.ActivePower": {
            "ioa": 102,
            "type": c104.Type.M_ME_NC_1,
            "node": None,
            "opc_type": ua.VariantType.Double
        },
    },
    "iec_to_opc": {
        # IEC-104 IOA -> OPC UA variable config
        5001: {
            "opc_name": "BESS.DispatchSetpoint",
            "opc_type": ua.VariantType.Double,
            "iec_type": c104.Type.C_SE_NC_1,  # Floating point
            "node": None
        },
        5002: {
            "opc_name": "BESS.ChargeDischargeStatus",
            "opc_type": ua.VariantType.Double,
            "iec_type": c104.Type.C_SE_NC_1,  # Single command
            "node": None
        },
    }
}

# Global Variables
opc_client = None
iec104_server = None
iec104_station = None
command_points = {}
main_event_loop = None  # Store reference to main event loop for threadsafe callbacks

# -------------- 2. Helper Functions --------------------

def get_iec104_type_for_opc_type(opc_type):
    """
    Map OPC UA variant types to appropriate IEC-104 command types.
    Returns the IEC-104 type that best matches the OPC UA type.
    """
    if opc_type in [ua.VariantType.Double, ua.VariantType.Float]:
        return c104.Type.C_SE_NC_1  # Floating point command
    elif opc_type in [ua.VariantType.Int16, ua.VariantType.Int32, ua.VariantType.UInt16, ua.VariantType.UInt32]:
        return c104.Type.C_SE_NB_1  # Floating point command
    else:
        return c104.Type.C_SE_NC_1  # Default to floating point

def convert_value_to_opc_type(value, opc_type):
    """
    Convert a value to the appropriate OPC UA type.
    """
    try:
        if opc_type in [ua.VariantType.Int16, ua.VariantType.Int32, ua.VariantType.UInt16, ua.VariantType.UInt32]:
            return int(value)
        elif opc_type in [ua.VariantType.Double, ua.VariantType.Float]:
            return float(value)
        else:
            return value
    except (ValueError, TypeError) as e:
        logging.warning(f"Failed to convert value {value} to type {opc_type}: {e}")
        return value

# -------------- 3. Gateway Logic --------------------

async def discover_nodes(opc_client):
    """
    Dynamically discovers OPC UA nodes and maps them to the MAPPING configuration.
    This is more scalable than hardcoding node names.
    """
    try:
        logging.info("--> Discovering OPC UA nodes dynamically...")
        objects = opc_client.get_objects_node()
        children = await objects.get_children()
        
        # Find the BESS object
        bess_node = None
        for child in children:
            display_name = await child.read_display_name()
            if "BESS" in str(display_name.Text):
                bess_node = child
                logging.info("✓ Found BESS object")
                break
        
        if not bess_node:
            logging.error("✗ BESS object not found in OPC UA server!")
            return False

        # Get all children of BESS
        bess_children = await bess_node.get_children()
        
        # Create a map of node names to nodes for quick lookup
        node_map = {}
        for child in bess_children:
            display_name = await child.read_display_name()
            name_str = str(display_name.Text)
            node_map[name_str] = child
            logging.debug(f"Found OPC UA node: {name_str}")

        # Try to map monitoring variables (opc_to_iec)
        unmapped_monitor = []
        for opc_var_name, config in MAPPING["opc_to_iec"].items():
            var_name = opc_var_name.split(".")[-1]  # Extract just the variable name (e.g., "SoC" from "BESS.SoC")
            if var_name in node_map:
                MAPPING["opc_to_iec"][opc_var_name]["node"] = node_map[var_name]
                logging.info(f"✓ Mapped monitoring variable: {opc_var_name} -> IOA {config['ioa']}")
            else:
                unmapped_monitor.append(opc_var_name)
                logging.warning(f"⚠ Could not find OPC UA node for {opc_var_name}")

        # Try to map command variables (iec_to_opc)
        unmapped_commands = []
        for ioa, config in MAPPING["iec_to_opc"].items():
            opc_var_name = config["opc_name"]
            var_name = opc_var_name.split(".")[-1]  # Extract just the variable name
            if var_name in node_map:
                MAPPING["iec_to_opc"][ioa]["node"] = node_map[var_name]
                logging.info(f"✓ Mapped command variable: {opc_var_name} (IOA {ioa})")
            else:
                unmapped_commands.append(opc_var_name)
                logging.warning(f"⚠ Could not find OPC UA node for {opc_var_name}")

        # Log summary
        total_mapped = len(MAPPING["opc_to_iec"]) - len(unmapped_monitor) + len(MAPPING["iec_to_opc"]) - len(unmapped_commands)
        total_required = len(MAPPING["opc_to_iec"]) + len(MAPPING["iec_to_opc"])
        logging.info(f"Node discovery complete: {total_mapped}/{total_required} variables mapped")

        # Return success even if some nodes are missing (partial operation)
        return len(unmapped_monitor) == 0 and len(unmapped_commands) == 0

    except Exception as e:
        logging.error(f"Error discovering nodes: {e}")
        return False

def command_callback(point: c104.Point, previous_info: c104.Information, message: c104.IncomingMessage) -> c104.ResponseState:
    """
    Triggered when an IEC-104 command is received.
    Looks up the mapping and writes the value to the OPC UA Server.
    Handles type conversion automatically based on the OPC UA target type.
    """
    ioa = point.io_address
    value = point.value
    
    logging.info(f"IEC-104 IN <-- Received command for IOA {ioa} with value {value}")
    
    if ioa in MAPPING["iec_to_opc"]:
        config = MAPPING["iec_to_opc"][ioa]
        node = config["node"]
        opc_type = config["opc_type"]
        opc_name = config["opc_name"]
        
        if node is None:
            logging.error(f"✗ Node for IOA {ioa} ({opc_name}) not initialized!")
            return c104.ResponseState.FAILURE
        
        # Convert value to the appropriate OPC UA type
        converted_value = convert_value_to_opc_type(value, opc_type)
        
        async def write_to_opc():
            try:
                variant_value = ua.Variant(converted_value, opc_type)
                await node.write_value(variant_value)
                logging.info(f"OPC-UA OUT --> Wrote {converted_value} ({opc_type}) to {opc_name}")
            except Exception as e:
                logging.error(f"✗ Failed to write to OPC UA node {opc_name}: {e}")
        
        # Use the stored main event loop (callback is called from c104's thread)
        if main_event_loop and main_event_loop.is_running():
            asyncio.run_coroutine_threadsafe(write_to_opc(), main_event_loop)
        else:
            logging.error(f"✗ Main event loop not available for writing to OPC UA")
            return c104.ResponseState.FAILURE
        return c104.ResponseState.SUCCESS
    else:
        logging.warning(f"⚠ No OPC UA mapping found for IOA {ioa}. Command ignored.")
        return c104.ResponseState.FAILURE

async def opc_ua_poller(opc_client, iec104_station):
    """
    Periodically reads data from mapped OPC UA nodes and updates
    the IEC-104 server's internal data points.
    Transmits updates to all connected clients using PERIODIC cause.
    """
    logging.info("Starting OPC UA data poller...")
    
    # Track previous values to detect changes
    previous_values = {}
    
    while True:
        try:
            for opc_var_name, config in MAPPING["opc_to_iec"].items():
                node = config["node"]
                
                # Skip if node wasn't discovered
                if node is None:
                    continue
                
                try:
                    # Read value from OPC UA
                    opc_value = await node.get_value()
                    ioa = config["ioa"]
                    new_value = float(opc_value)
                    
                    # Get the IEC-104 point
                    point = iec104_station.get_point(ioa)
                    
                    # Update the value
                    point.value = new_value
                    
                    # Transmit to all connected clients (PERIODIC cause for unsolicited updates)
                    try:
                        point.transmit(c104.Cot.PERIODIC)
                        logging.debug(f"OPC-UA IN <-- {opc_var_name} = {new_value:.2f} | IEC-104 OUT --> IOA {ioa} (PERIODIC)")
                    except Exception as e:
                        logging.warning(f"⚠ Failed to transmit IOA {ioa}: {e}")
                    
                except Exception as e:
                    logging.warning(f"⚠ Error polling {opc_var_name}: {e}")
        
        except Exception as e:
            logging.error(f"Error during OPC UA polling loop: {e}")
        
        await asyncio.sleep(POLLING_INTERVAL_SECONDS)

# ------------- 4. MAIN EXECUTION --------------------

async def main():
    """
    Initializes and runs the Gateway components.
    More resilient: continues operation even if some nodes are not found.
    """
    
    # Configure logging
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(levelname)s - %(message)s',
        force=True
    )
    
    # Silence verbose library logs
    logging.getLogger('asyncua').setLevel(logging.WARNING)
    logging.getLogger('c104').setLevel(logging.INFO)
    
    global opc_client, iec104_server, iec104_station, main_event_loop
    
    # Store reference to the main event loop for use in callbacks
    main_event_loop = asyncio.get_event_loop()
    
    opc_client = Client(url=OPC_UA_SERVER_URL)
    
    try:
        # Connect to OPC UA server
        await opc_client.connect()
        logging.info(f"✓ Connected to OPC UA Server at {OPC_UA_SERVER_URL}")
        
        # Discover nodes dynamically
        nodes_found = await discover_nodes(opc_client)
        if not nodes_found:
            logging.warning("⚠ Some OPC UA nodes could not be discovered. Continuing with partial operation...")
        
        # Initialize IEC-104 server
        iec104_server = c104.Server(ip=IEC104_SERVER_IP, port=IEC104_SERVER_PORT)
        logging.info(f"✓ IEC-104 Server initialized on {IEC104_SERVER_IP}:{IEC104_SERVER_PORT}")
        
        # Add station
        iec104_station = iec104_server.add_station(common_address=IEC104_COMMON_ADDRESS)
        logging.info(f"  - Station added with common address {IEC104_COMMON_ADDRESS}")
        
        # Add monitoring points (opc_to_iec)
        for opc_var_name, config in MAPPING["opc_to_iec"].items():
            if config["node"] is not None:  # Only add if node was discovered
                iec104_station.add_point(io_address=config["ioa"], type=config["type"])
                logging.info(f"  - Added measurement point IOA {config['ioa']} for {opc_var_name}")
            else:
                logging.warning(f"  - Skipped measurement point for {opc_var_name} (node not found)")
        
        # Add command points (iec_to_opc)
        for ioa, config in MAPPING["iec_to_opc"].items():
            if config["node"] is not None:  # Only add if node was discovered
                iec_type = config["iec_type"]
                point = iec104_station.add_point(io_address=ioa, type=iec_type)
                point.on_receive(command_callback)
                command_points[ioa] = point
                logging.info(f"  - Added command point IOA {ioa} for {config['opc_name']} ({iec_type})")
            else:
                logging.warning(f"  - Skipped command point for {config['opc_name']} (node not found)")
        
        # Start IEC-104 server in executor
        def start_iec104():
            iec104_server.start()
        
        loop = asyncio.get_event_loop()
        server_task = loop.run_in_executor(None, start_iec104)
        poller_task = asyncio.create_task(opc_ua_poller(opc_client, iec104_station))
        
        logging.info("✓ Gateway is now running. Press Ctrl+C to stop.")
        
        # Keep both tasks running
        await asyncio.gather(server_task, poller_task)
        
    except Exception as e:
        logging.critical(f"A critical error occurred: {e}")
        
    finally:
        if opc_client:
            await opc_client.disconnect()
            logging.info("Disconnected from OPC UA server")
        
        if iec104_server:
            iec104_server.stop()
            logging.info("Stopped IEC-104 server")
        
        logging.info("✓ Gateway shutdown complete.")

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logging.info("Gateway shutting down...")