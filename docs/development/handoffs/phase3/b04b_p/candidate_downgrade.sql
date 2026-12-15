-- B04B-P candidate downgrade (PROPOSED, NOT A MIGRATION). Refuses while any row exists: a provider row is evidence of a
-- registration, and the verification row is the evidence a quote relied on. There is no override.
DO $downgrade$
BEGIN
    LOCK TABLE public.provider_registrations, public.indexer_stream_verifications IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT 1 FROM public.provider_registrations) THEN
        RAISE EXCEPTION 'provider_registrations holds rows; they are evidence and there is no override';
    END IF;
    IF EXISTS (SELECT 1 FROM public.indexer_stream_verifications) THEN
        RAISE EXCEPTION 'indexer_stream_verifications holds rows; they are evidence and there is no override';
    END IF;
END;
$downgrade$;
REVOKE SELECT (user_id) ON public.workers FROM gpm_manager_rw;
DROP TABLE public.provider_registrations;
DROP TABLE public.indexer_stream_verifications;
DROP FUNCTION public.fn_provider_registrations_guard();
DROP FUNCTION public.fn_indexer_stream_verifications_guard();
