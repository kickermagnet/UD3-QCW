/* Part of UD3, a Tesla coil driver. MIT License, see the LICENSE file. */
#include <cytypes.h>
#ifndef MYEEPROM_H
#define MYEEPROM_H

//the ID will be stored in the last row, 127
#define ID_ROW  127;

void get_configuration (void);
void store_configuration (void);  
void store_setting(uint8 setting_id, uint32 setting_data);
void store_id(void);

#endif

//[] END OF FILE
