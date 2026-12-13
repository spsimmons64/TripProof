-- The note under the OIG exclusion check is removed; the requirement shows without it.
UPDATE compliancerules SET note = NULL WHERE code = 'EXCLUSION_OIG_LEIE';
