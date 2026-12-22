MODULE_big = axr
OBJS = axr.o axr_resolve.o
EXTENSION = axr
DATA = axr--0.1.sql
PG_CONFIG ?= pg_config
PG_CFLAGS = -Wall -Wmissing-prototypes -Werror=implicit-function-declaration
PGXS := $(shell $(PG_CONFIG) --pgxs)
include $(PGXS)
