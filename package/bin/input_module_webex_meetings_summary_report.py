import json
from datetime import datetime, timedelta, timezone

from webex_constants import (
    _MEETINGS_ENDPOINT,
    _MEETING_USAGE_REPORTS_ENDPOINT,
    _MEETING_ATTENDEE_REPORTS_ENDPOINT,
    _RESPONSE_TAG_MAP
)
from webex_api_client import paging_get_request_to_webex
from oauth_helper import get_valid_access_token, get_account_oauth_config
from webex_utils import get_time_span

'''
    IMPORTANT
    Edit only the validate_input and collect_events functions.
    Do not edit any other part in this file.
    This file is generated only once when creating the modular input.
'''
'''
# For advanced users, if you want to create single instance mod input, uncomment this method.
def use_single_instance_mode():
    return True
'''

def get_scheduled_meeting_ids(helper, meeting_usage_reports, request_args):
    """
    {meetingId: scheduledMeetingId} for the meetings in these usage reports.

    A report names only the meeting instance.  The scheduled meeting it belongs to
    is on the meeting itself, so list each host's ended meetings and match on id.
    It has to be asked host by host: without hostEmail, Webex lists only the
    meetings of the user the token belongs to.

    A host whose list fails is logged and skipped.  Their reports are still
    written, just without a scheduledMeetingId.
    """
    starts_by_host = {}
    for report in meeting_usage_reports:
        if report.get("hostEmail"):
            start = datetime.strptime(report["start"], "%Y-%m-%dT%H:%M:%SZ")
            starts_by_host.setdefault(report["hostEmail"], []).append(start)

    scheduled_ids = {}
    margin = timedelta(hours=1)
    for host_email, starts in starts_by_host.items():
        params = {
            "meetingType": "meeting",
            "state": "ended",
            "hostEmail": host_email,
            "from": (min(starts) - margin).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "to": (max(starts) + margin).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        try:
            meetings = paging_get_request_to_webex(
                helper,
                request_args["base_endpoint"],
                _MEETINGS_ENDPOINT,
                request_args["access_token"],
                request_args["refresh_token"],
                request_args["account_name"],
                request_args["client_id"],
                request_args["client_secret"],
                params,
                _RESPONSE_TAG_MAP[_MEETINGS_ENDPOINT],
            )
        except Exception as e:
            helper.log_error("[-] Could not list meetings for host {}, so {} meeting report(s) will have no scheduledMeetingId: {}".format(host_email, len(starts), e))
            continue
        for meeting in meetings:
            if meeting.get("scheduledMeetingId"):
                scheduled_ids[meeting["id"]] = meeting["scheduledMeetingId"]

    # Webex can also answer without error and leave a meeting out.
    missing = [r["meetingId"] for r in meeting_usage_reports if r["meetingId"] not in scheduled_ids]
    if missing:
        helper.log_warning("[-] No scheduledMeetingId for {} of {} meeting report(s): {}".format(len(missing), len(meeting_usage_reports), ", ".join(missing)))
    return scheduled_ids


def collect_events(helper, ew):

    # insert input values into the url and/or header (helper class handles credential store)
    opt_start_time = helper.get_arg('start_time')
    opt_end_time = helper.get_arg('end_time')
    opt_site_url = helper.get_arg('site_url')

    # Get account info
    opt_global_account = helper.get_arg("global_account")
    account_name = opt_global_account.get("name")
    client_id, client_secret, stored_access_token, stored_refresh_token, auth_type = get_account_oauth_config(opt_global_account)
    base_endpoint = opt_global_account.get("endpoint")
    
    # check the checkpoint
    # get startdate from checkpoint
    last_timestamp_checkpoint_key = "{}_meeting_report_last_timestamp".format(
        helper.get_input_stanza_names()
    )
    timestamp = helper.get_check_point(last_timestamp_checkpoint_key)
    helper.log_debug("[-] last time timestamp: {}".format(timestamp))
    
    # End time is has a different validation for this input
    start_time, _ = get_time_span(opt_start_time, opt_end_time, timestamp, "%Y-%m-%dT%H:%M:%SZ")
    
    # 24 hours delay
    now_delay = datetime.now(timezone.utc) - timedelta(hours=24)
    
    if opt_end_time and datetime.strptime(opt_end_time, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) < now_delay:
        end_time = opt_end_time
    else:
        end_time = now_delay.strftime("%Y-%m-%dT%H:%M:%SZ")
    
    # if start time is not returned it means it has completed the ingestion
    if not start_time:
        helper.log_info(
            "[-] Finished ingestion for time range {start_time} - {end_time}".format(
                start_time=opt_start_time, end_time=opt_end_time
            )
        )
        return
    
    access_token, refresh_token = get_valid_access_token(helper, account_name, client_id, client_secret, stored_access_token, stored_refresh_token, base_endpoint, auth_type)

    # construct the request params for meetings endpoint
    meeting_usage_reports_params = {"siteUrl": opt_site_url}
    meeting_usage_reports_params["from"] = start_time
    meeting_usage_reports_params["to"] = end_time
    helper.log_debug("[-] starting the ingestion for range [{start_time} - {end_time}]".format(start_time=meeting_usage_reports_params["from"], end_time=meeting_usage_reports_params["to"]))

    # fetching the meetings data
    meeting_usage_reports = paging_get_request_to_webex(
        helper,
        base_endpoint,
        _MEETING_USAGE_REPORTS_ENDPOINT,
        access_token,
        refresh_token,
        account_name,
        client_id,
        client_secret,
        meeting_usage_reports_params,
        _RESPONSE_TAG_MAP[_MEETING_USAGE_REPORTS_ENDPOINT],
    )
    helper.log_debug("[-] meeting usage reports data size: {}".format(len(meeting_usage_reports)))

    # only ingest the events that happened after the last checkpoint time
    # write meetings data into Splunk

    try:
        checkpoint_value = helper.get_check_point(last_timestamp_checkpoint_key) or opt_start_time
        checkpoint_time = datetime.strptime(checkpoint_value,"%Y-%m-%dT%H:%M:%SZ")

        scheduled_ids = get_scheduled_meeting_ids(
            helper,
            [m for m in meeting_usage_reports if datetime.strptime(m["start"], "%Y-%m-%dT%H:%M:%SZ") > checkpoint_time],
            {
                "base_endpoint": base_endpoint,
                "access_token": access_token,
                "refresh_token": refresh_token,
                "account_name": account_name,
                "client_id": client_id,
                "client_secret": client_secret,
            },
        )

        for meeting in meeting_usage_reports:
            # compare the meeting start time with the last checkpoint time
            last_checkpoint_value = helper.get_check_point(last_timestamp_checkpoint_key) or opt_start_time
            last_checkpoint_time = datetime.strptime(last_checkpoint_value,"%Y-%m-%dT%H:%M:%SZ")
            
            meeting_start_time = datetime.strptime(meeting["start"], "%Y-%m-%dT%H:%M:%SZ")
            # ingest the meetings that happened after the last ingestion
            if meeting_start_time > last_checkpoint_time:
                # fetching the attendees data
                try:
                    # Use meetingId as path params for attendees endpoint
                    meeting_id = meeting["meetingId"]

                    # get request params for attendees endpoint
                    attendees_params = meeting_usage_reports_params.copy()
                    # reset offset to 0 at the beginning of each meeting
                    attendees_params["offset"] = 0
                    attendees = paging_get_request_to_webex(
                        helper,
                        base_endpoint,
                        _MEETING_ATTENDEE_REPORTS_ENDPOINT.format(
                            meeting_id=meeting_id
                        ),
                        access_token,
                        refresh_token,
                        account_name,
                        client_id,
                        client_secret,
                        attendees_params,
                        _RESPONSE_TAG_MAP[_MEETING_ATTENDEE_REPORTS_ENDPOINT],
                    )
                    helper.log_debug(
                        "[-] attendees data size: {}".format(len(attendees))
                    )
                except Exception as e:
                    helper.log_error(
                        "[-] Error happened while fetching attendees data into Splunk: {}".format(
                            e
                        )
                    )
                    raise e
                try:
                    # write attendees into splunk
                    for attendee in attendees:
                        if meeting_id in scheduled_ids:
                            attendee["scheduledMeetingId"] = scheduled_ids[meeting_id]
                        # set join_time as event timestamp
                        join_time = datetime.strptime(
                            attendee["joinedTime"], "%Y-%m-%dT%H:%M:%SZ"
                        )
                        event_timestamp = (
                            join_time - datetime(1970, 1, 1)
                        ).total_seconds()

                        attendee_event = helper.new_event(
                            source=helper.get_input_type() + "://" + helper.get_input_stanza_names(),
                            index=helper.get_output_index(),
                            sourcetype="cisco:webex:meeting:attendee:reports",
                            data=json.dumps(attendee),
                            time=event_timestamp,
                        )
                        ew.write_event(attendee_event)
                    helper.log_debug(
                        "[-] Successfully wrote {} attendees for meeting {}".format(
                            len(attendees), meeting_id
                        )
                    )
                except Exception as e:
                    helper.log_error(
                        "[-] Error happened while writing attendees data into Splunk: {}".format(
                            e
                        )
                    )
                    raise e

                if meeting_id in scheduled_ids:
                    meeting["scheduledMeetingId"] = scheduled_ids[meeting_id]

                # write the meeting into Splunk after all participants was successfully written to Splunk
                # set the start_time as event timestamp
                event_start_time = datetime.strptime(
                    meeting["start"], "%Y-%m-%dT%H:%M:%SZ"
                )
                event_time = (event_start_time - datetime(1970, 1, 1)).total_seconds()

                meeting_event = helper.new_event(
                    source=helper.get_input_type() + "://" + helper.get_input_stanza_names(),
                    index=helper.get_output_index(),
                    sourcetype="cisco:webex:meeting:usage:reports",
                    data=json.dumps(meeting),
                    time=event_time,
                )
                ew.write_event(meeting_event)

                # save the max start_time as checkpoint for next ingestion
                checkpoint_time = max(checkpoint_time, event_start_time)
        helper.save_check_point(last_timestamp_checkpoint_key, checkpoint_time.strftime("%Y-%m-%dT%H:%M:%SZ"))
        helper.log_debug(
            "[-] Saved checkpoint: Last run time saved: {}".format(
                helper.get_check_point(last_timestamp_checkpoint_key)
            )
        )
    except Exception as e:
        helper.log_error(
            "[-] Error happened while writing data into Splunk: {}".format(e)
        )
        raise e

    



