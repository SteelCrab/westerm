// Read the kernel's resource accounting for one Westerm host process.
#include <libproc.h>
#include <mach/mach_time.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/resource.h>

int main(int argc, char **argv) {
    struct rusage_info_v6 usage = {0};
    mach_timebase_info_data_t timebase;
    if (argc != 2 || proc_pid_rusage(atoi(argv[1]), RUSAGE_INFO_V6, (rusage_info_t *)&usage)
        || mach_timebase_info(&timebase)) {
        return 1;
    }
    double cpu_ms = (usage.ri_user_time + usage.ri_system_time)
                    * (double)timebase.numer / timebase.denom / 1e6;
    printf("%.6f %llu %llu %llu\n", cpu_ms, usage.ri_energy_nj,
           usage.ri_lifetime_max_phys_footprint, usage.ri_phys_footprint);
    return 0;
}
