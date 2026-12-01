# Vendored-From: https://github.com/snowballstem/snowball
# Commit: cd195b51e948a902a4312f023f4a14392516a543
# Path: snowballstemmer-3.1.1/snowballstemmer/among.py (whole PyPI wheel file)
# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2001, Dr Martin Porter
# Copyright (c) 2004,2005, Richard Boulton
# Copyright (c) 2013, Yoshiki Shibukawa
# Copyright (c) 2006-2025, Olly Betts
# Modified-By-Koan: provenance header only; generated logic and relative imports unchanged.
# Distribution: snowballstemmer 3.1.1; wheel SHA256
# 7e207fa178741da09cdee59d3ecec3827ad5f92b1fc5c9ff3755b639f71f5752

class Among:
    def __init__(self, s, substring_i, result, method=None):
        """
        @ivar s search string
        @ivar substring index to longest matching substring
        @ivar result of the lookup
        @ivar method method to use if substring matches
        """
        self.s = s
        self.substring_i = substring_i
        self.result = result
        self.method = method
