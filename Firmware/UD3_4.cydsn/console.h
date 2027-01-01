/* ========================================
 * ASCII serial console, see CONSOLE.md for the command list
 * ========================================
*/
#ifndef CONSOLE_H
#define CONSOLE_H

#include <cytypes.h>

#define UD3_FW_VERSION      "4.12"

void console_init(void);
void console_service(void);                     //call from the main loop
void console_tx_service(void);                  //called by the qcw tick, moves text into the UART FIFO
void console_tx_flush(void);
void console_rx_isr(uint8 status, uint8 data);  //called by the UART receive interrupt
void console_trigger_event(uint8 state);        //called by the external trigger interrupts

#endif
//[] END OF FILE
