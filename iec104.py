import asyncio
import logging
import c104

# --- 1. CONFIGURATION ---
GATEWAY_IP = "127.0.0.1"
GATEWAY_PORT = 2404
COMMON_ADDRESS = 47

# IOAs for the commands we want to send
SETPOINT_IOA = 5001
STATUS_COMMAND_IOA = 5002

async def main():
    """
    This script runs an IEC-104 client to interact with the gateway.
    """
    logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

    # --- 3. Client Setup ---
    logging.info(f"Setting up IEC-104 client...")
    client = None
    try:
        # Create the client
        client = c104.Client(tick_rate_ms=100)
        
        # Add connection to the gateway server
        logging.info(f"Adding connection to gateway at {GATEWAY_IP}:{GATEWAY_PORT}...")
        connection = client.add_connection(
            ip=GATEWAY_IP,
            port=GATEWAY_PORT,
            init=c104.Init.INTERROGATION
        )
        
        # Add a remote station
        station = connection.add_station(common_address=COMMON_ADDRESS)
        
        # Add measurement points (for reading from gateway)
        logging.info("Adding measurement points...")
        meas_point_101 = station.add_point(io_address=101, type=c104.Type.M_ME_NC_1)  # SoC
        meas_point_102 = station.add_point(io_address=102, type=c104.Type.M_ME_NC_1)  # ActivePower
        
        logging.info("Measurement points added. Values will be updated in the background.")
        
        # Add command points (for sending to gateway)
        logging.info("Adding command points...")
        setpoint_command_point = station.add_point(io_address=SETPOINT_IOA, type=c104.Type.C_SE_NC_1) 
        status_command_point = station.add_point(io_address=STATUS_COMMAND_IOA, type=c104.Type.C_SE_NC_1)
        
        # --- 4. Start the client ---
        logging.info("Starting IEC-104 client...")
        loop = asyncio.get_event_loop()
        client_task = loop.run_in_executor(None, client.start)
        
        # Give the client time to connect and perform interrogation
        await asyncio.sleep(3)
        
        if not connection.is_connected:
            logging.error("Failed to connect to gateway!")
            return
        
        logging.info("Connected to gateway!")
        
        # Wait a bit more for data to populate
        await asyncio.sleep(2)
        
        # --- 5. Interactive Command Loop ---
        print("\n" + "="*50)
        print("Interactive IEC-104 Client")
        print("="*50)
        print("Commands:")
        print("  'set <value>'  - Send a dispatch setpoint (e.g., set 75.5)")
        print("  'charge'       - Send command to start charging")
        print("  'discharge'    - Send command to start discharging")
        print("  'idle'         - Send command to go idle")
        print("  'read'         - Read current values from the gateway")
        print("  'exit'         - Quit the client")
        print("="*50 + "\n")
        
        while connection.is_connected:
            try:
                user_input = await asyncio.to_thread(input, "Enter command: ")
                parts = user_input.lower().split()
                if not parts:
                    continue
                
                command = parts[0]
                
                if command == 'exit':
                    logging.info("Exiting client...")
                    break
                
                elif command == 'read':
                    logging.info("Current values:")
                    # Cast the custom c104 type to a standard float before formatting
                    soc_val = f"{float(meas_point_101.value):.2f}" if meas_point_101.value is not None else "N/A"
                    power_val = f"{float(meas_point_102.value):.2f}" if meas_point_102.value is not None else "N/A"
                    logging.info(f"  SoC (IOA 101):         {soc_val}")
                    logging.info(f"  ActivePower (IOA 102): {power_val}")
                
                elif command == 'set' and len(parts) > 1:
                    try:
                        setpoint_value = float(parts[1])
                        setpoint_command_point.value = setpoint_value
                        logging.info(f"Sending DispatchSetpoint command to IOA {SETPOINT_IOA} with value {setpoint_value}...")
                        # Use c104.Cot.ACTIVATION for command transmit
                        setpoint_command_point.transmit(c104.Cot.ACTIVATION)
                        logging.info(f"✓ Command sent successfully")
                    except ValueError:
                        logging.error("✗ Invalid value. Please enter a number for the setpoint.")
                    except Exception as e:
                        logging.error(f"✗ Failed to send command: {e}")
                
                elif command in ['charge', 'discharge', 'idle']:
                    try:
                        # Float Values
                        status_map = {'charge': 1.0, 'discharge': -1.0, 'idle': 0.0}
                        status_value = status_map[command]
                        
                        status_command_point.value = status_value
                        
                        logging.info(f"Sending Status command '{command.upper()}' ({status_value}) to IOA {STATUS_COMMAND_IOA}...")
                        
                        # bool_cmd = (status_value != 0)
                        # status_command_point.value = bool_cmd
                        status_command_point.transmit(c104.Cot.ACTIVATION)
                        
                        # logging.info(f"✓ Command sent successfully (mapped {status_value} -> {bool_cmd})")
                    
                    except Exception as e:
                        logging.error(f"✗ Failed to send command: {e}")

                else:
                    logging.warning("Unknown command. Type 'set <value>', 'charge', 'discharge', 'idle', 'read', or 'exit'.")

            except (EOFError, KeyboardInterrupt):
                logging.info("Input stream closed, exiting...")
                break
            except Exception as e:
                logging.error(f"Error in command loop: {e}")
                continue  # Changed from break to continue for resilience

    except Exception as e:
        logging.critical(f"A critical error occurred: {e}")
    
    finally:
        if client:
            logging.info("Shutting down client...")
            client.stop()
            logging.info("✓ Client stopped")

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logging.info("Client shutdown requested.")