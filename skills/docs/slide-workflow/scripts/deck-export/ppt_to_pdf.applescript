-- Save a PPTX as PDF with PowerPoint for Mac.
-- Usage: osascript ppt_to_pdf.applescript <in.pptx> <out.pdf>
-- Both paths must be inside the PowerPoint container (the app is sandboxed).
--
-- Trap (PowerPoint 16.19, 2026-11-16): an open request sent while PowerPoint
-- starts fails. PowerPoint shows a hidden alert "Sorry, we couldn't find ...",
-- and while that alert stays, every later command fails with error -50.
-- After OK, a second alert "PowerPoint can't open this type of file" stays and
-- blocks the next run. Thus this script starts PowerPoint first, waits, checks
-- that the file opened, and clicks OK on alerts that have only an OK button.
-- A dialog with a choice (Save, Don't Save, Cancel) is never touched.

on run argv
	set inPath to item 1 of argv
	set outPath to item 2 of argv
	set docName to do shell script "basename " & quoted form of inPath
	tell application "System Events" to set wasRunning to (exists process "Microsoft PowerPoint")
	if not wasRunning then
		tell application "Microsoft PowerPoint" to launch
		delay 6
	end if
	repeat with attempt from 1 to 2
		my dismissAlerts()
		try
			tell application "Microsoft PowerPoint" to open POSIX file inPath
		end try
		repeat 30 times
			if my isOpen(docName) then exit repeat
			if my dismissAlerts() then exit repeat
			delay 1
		end repeat
		if my isOpen(docName) then exit repeat
		delay 5
	end repeat
	if not my isOpen(docName) then error "PowerPoint did not open " & inPath
	tell application "Microsoft PowerPoint"
		set p to presentation docName
		save p in POSIX file outPath as save as PDF
		close p saving no
	end tell
	my dismissAlerts()
	tell application "Microsoft PowerPoint"
		if not wasRunning and (count presentations) is 0 then quit
	end tell
end run

on isOpen(docName)
	try
		tell application "Microsoft PowerPoint" to return (exists presentation docName)
	on error
		return false
	end try
end isOpen

-- Click OK on each PowerPoint alert whose only button is OK.
-- Return true if one was found.
on dismissAlerts()
	set found to false
	try
		tell application "System Events" to tell process "Microsoft PowerPoint"
			repeat 5 times
				set hit to false
				repeat with w in (windows whose subrole is "AXDialog")
					if (count buttons of w) is 1 and (name of button 1 of w) is "OK" then
						click button 1 of w
						set hit to true
						set found to true
						delay 1
						exit repeat
					end if
				end repeat
				if not hit then exit repeat
			end repeat
		end tell
	end try
	return found
end dismissAlerts
