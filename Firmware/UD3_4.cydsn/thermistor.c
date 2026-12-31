/* Part of UD3, a Tesla coil driver. MIT License, see the LICENSE file. */
#include <device.h>
#include "thermistor.h"
#include "telemetry.h"
#include "UD3config.h"
#include "charging.h"

const uint8 temp_table[] = {
0	,   5	,   10	,   15	,   20	,   25	,   30	,   35	,   40	,   45	,   50	,   55	,   60	,   65	,   70	,   75	,
80	,   85	,   90	,   95	,   100	,   105	,   110	,   115	,   120	,   125	,   130	,   135	,   140	,   145	,   150	,   155	};

const uint16 res_table[] = {
27396,  22140,  17999,  14716,  12099,  10000,  8308,   6936,   5819,   4904,   4151,   3529,   3012,   2582,   2221,   1918,
1663 ,   1446,   1262,   1105,   970 ,   855 ,   755,   669	,   594	,   529	,   473	,   423	,   380	,   342	,   308 ,   279	};

CY_ISR(therm_sample_ISR)
{
    uint8 fault = run_temp_check();
    if(fault)
    {
        temp_fault_counter++;
        if(temp_fault_counter > TEMP_FAULT_COUNTER_MAX)
        {
            telemetry.bus_status = BUS_TEMP1_FAULT;
            bus_fault = (fault & TEMP1_FAULT) ? BUS_TEMP1_FAULT : BUS_TEMP2_FAULT;
            bus_command = BUS_COMMAND_FAULT;
        }    
    }
    else
    {
    //    system_fault_Control = 1;
        temp_fault_counter = 0;
    }
}

void initialize_thermistor (void)
{
    IDAC_therm_Start();
    ADC_therm_Start();
    IDAC_therm_SetValue(THERM_DAC_VAL);
    //this enables the thermistor conversion ISR  
    therm_sample_StartEx(therm_sample_ISR);

    temp_fault_counter = 0;
        
    /* Variable declarations for therm1_dma */
    /* Move these variable declarations to the top of the function */
    uint8 therm_dma_Chan;
    uint8 therm_dma_TD[1];
    therm_dma_Chan = therm_dma_DmaInitialize(therm_dma_BYTES_PER_BURST, therm_dma_REQUEST_PER_BURST, 
        HI16(therm_dma_SRC_BASE), HI16(therm_dma_DST_BASE));
    therm_dma_TD[0] = CyDmaTdAllocate();
    CyDmaTdSetConfiguration(therm_dma_TD[0], 4, therm_dma_TD[0], TD_INC_DST_ADR);
    CyDmaTdSetAddress(therm_dma_TD[0], LO16((uint32)ADC_therm_SAR_WRK0_PTR), LO16((uint32)therm_sample));
    CyDmaChSetInitialTd(therm_dma_Chan, therm_dma_TD[0]);
    CyDmaChEnable(therm_dma_Chan, 1);
    
}

uint8 get_temp (uint8 input)
{
    uint8 a;
    uint32 res;
    uint16 res1;
    uint16 res2;
    uint8 temp1;
    uint16 temp;
    
    //we need to convert this voltage into a resistance and then a temperature
    //the value 1221 comes from 5V/4095 * 1000000, the 1M is because the current is in uA    
    
    if(input == 1)
    {   
        res = (therm_sample[0]*1221)/(THERM_DAC_VAL*THERM_DAC_STEP) - RES_SHORT;//gives resistance in ohms
    }
    else if(input == 2)
    {   
        res = (therm_sample[1]*1221)/(THERM_DAC_VAL*THERM_DAC_STEP) - RES_SHORT;//gives resistance in ohms
    }
    //next, sort through the resistance table to find the nearest resistance match
    for(a = 0; a < RES_TABLE_SIZE; a++)
    {
        if(res < res_table[a])
        {
            res1 = res_table[a];
            res2 = res_table[a+1];
            temp1 = temp_table[a+1];
        }
    }
    //do a linear interpolation to find the temperature between those 2 resistance values
    temp = temp1 - ((((float)res - (float)res2)/((float)res1-(float)res2)))*TEMP_INC;
    return (uint8)temp;
}    

uint8 run_temp_check (void)
{
//this function looks at all the thermistor temperatures, compares them against limits and returns any faults
    uint8 fault = 0;
    telemetry.temp1 = get_temp(1);
    telemetry.temp2 = get_temp(2);
    
    if(telemetry.temp1 > config.temp1_max)
    {
        fault |= TEMP1_FAULT;
    }
    if(telemetry.temp2 > config.temp2_max)
    {
        fault |= TEMP2_FAULT;
    }
    
    if(telemetry.temp1 > config.temp1_setpoint)
    {
        fan_ctrl_Control = 1;
    }
    else if(telemetry.temp1 < config.temp1_setpoint)
    {
        fan_ctrl_Control = 0;
    }    
    return fault;
}
/* [] END OF FILE */
